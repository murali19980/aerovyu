import abc
import asyncio
import json
import logging
import time
from typing import Dict, List, Any, Optional, Union

# Import for type checking if needed
from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core.circuit_breaker import CircuitBreaker
from aerovyu.core.wiki_helper import append_wiki_entry, reconcile_provisional_writes
from aerovyu.core.schema import Message
from aerovyu.core.exceptions import InvalidToken, TokenExpired

logger = logging.getLogger("aerovyu")
activity_logger = logging.getLogger("aerovyu.activity")


class BaseAgent(abc.ABC):
    """Abstract BaseAgent representing the core template of all AeroVyu agents.

    Coordinates queue listening, JWT authentication, operational circuit breaker states,
    and self-healing knowledge wiki interactions.
    """

    def __init__(
        self,
        agent_id: str,
        capabilities: List[str],
        bus: MessageBus,
        token_authority: TokenAuthority,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
    ):
        """Initializes the BaseAgent.

        Args:
            agent_id: System-wide unique identifier for this agent.
            capabilities: List of capability permission strings possessed by this agent.
            bus: Reference to the shared MessageBus.
            token_authority: Reference to the shared TokenAuthority.
            wiki_index: Pre-parsed structured wiki database index.
            circuit_breaker: Optional custom circuit breaker instance.
        """
        self.agent_id = agent_id
        self.capabilities = capabilities
        self.bus = bus
        self.token_authority = token_authority
        self.wiki_index = wiki_index if wiki_index is not None else {}
        self.circuit_breaker = circuit_breaker or CircuitBreaker()

        self._running = False
        self._degraded = False
        self._consecutive_token_failures = 0
        self.retry_config_overrides: Dict[str, Any] = {}

        # Non-blocking automatic registration task
        asyncio.create_task(self.bus.register(self.agent_id, self.capabilities))

        # Subscribe to circuit breaker force-reset
        try:
            self.bus.subscribe("circuit_breaker.force_reset", self._handle_breaker_reset)
        except Exception:
            pass

        # Perform boot-up clean-up of stale failure entries
        self._cleanup_stale_wiki_entries()

        # Register the agent in system_state global agents registry
        import aerovyu.core.system_state as ss
        ss.agents[self.agent_id] = self


    @abc.abstractmethod
    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Abstract message processor to be implemented by child concrete agents."""
        pass

    async def send_response(self, original_msg: Union[Message, Dict[str, Any]], result_payload: Dict[str, Any]) -> None:
        """Helper to build and route a response envelope back to the original sender."""
        orig_sender = original_msg.get("sender") if isinstance(original_msg, dict) else original_msg.sender
        orig_corr_id = (
            original_msg.get("correlation_id") if isinstance(original_msg, dict) else original_msg.correlation_id
        )
        orig_token = original_msg.get("token") if isinstance(original_msg, dict) else original_msg.token

        if "feedback" not in result_payload:
            result_payload["feedback"] = {"confidence": 0.5, "notes": "No feedback provided", "warnings": []}

        response = {
            "sender": self.agent_id,
            "receiver": orig_sender,
            "correlation_id": orig_corr_id,
            "token": orig_token,
            "type": "response",
            "payload": result_payload,
        }
        try:
            await self.bus.send_message(orig_sender, response)
        except Exception as _send_err:
            # Sender may be unregistered (e.g. ephemeral test agent). Log and swallow.
            from aerovyu.core.exceptions import AgentNotFound
            if isinstance(_send_err, AgentNotFound):
                logger.debug(
                    f"Agent '{self.agent_id}': send_response could not route to "
                    f"'{orig_sender}' (not registered). Response dropped silently."
                )
            else:
                raise

    def _check_wiki(self, error_type: str) -> Optional[Dict[str, Any]]:
        """Scans the wiki index to locate the most recent resolution strategy for an error.

        Returns:
            Dictionary entry representing the resolution plan, or None.
        """
        if not self.wiki_index:
            return None

        normalized = error_type.lower().strip()
        entries = self.wiki_index.get(normalized, [])
        if not entries:
            return None

        # Return entry with latest timestamp (comparable ISO string format)
        try:
            return max(entries, key=lambda x: x.get("timestamp", ""))
        except Exception:
            return entries[-1]

    def apply_retry_params(self, params: Dict[str, Any]) -> None:
        """Merges agent-specific retry parameters into the configuration."""
        self.retry_config_overrides.update(params)

    def _log_activity(
        self,
        correlation_id: str,
        direction: str,
        status: str,
        token_valid: bool,
        circuit_breaker: str,
        error: Optional[str] = None,
    ) -> None:
        """Emits structured JSON line log metrics for activity audits."""
        log_payload = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "agent_id": self.agent_id,
            "correlation_id": correlation_id,
            "direction": direction,
            "status": status,
            "token_valid": token_valid,
            "circuit_breaker": circuit_breaker,
        }
        if error:
            log_payload["error"] = error

        activity_logger.info(json.dumps(log_payload))

    async def run(self) -> None:
        """Primary execution loop for the agent.

        Listens to the ephemeral MessageBus queue, verifies JWT capability permissions,
        applies circuit-breaker constraints, handles failures, and logs activity metrics.
        """
        # Wait a tick for registration to complete
        await asyncio.sleep(0.1)

        try:
            queue = await self.bus.get_queue(self.agent_id)
        except Exception as e:
            logger.critical(f"Agent '{self.agent_id}' failed to retrieve queue: {e}")
            return

        self._running = True
        logger.info(f"Agent '{self.agent_id}' is online and running.", extra={"agent_id": self.agent_id})

        while self._running:
            try:
                msg = await queue.get()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error reading queue for agent '{self.agent_id}': {e}")
                continue

            # Extract headers safely
            sender = msg.get("sender") if isinstance(msg, dict) else msg.sender
            correlation_id = msg.get("correlation_id") if isinstance(msg, dict) else msg.correlation_id
            token = msg.get("token") if isinstance(msg, dict) else msg.token
            msg_type = msg.get("type") if isinstance(msg, dict) else msg.type

            payload = msg.get("payload") if isinstance(msg, dict) else getattr(msg, "payload", {})
            action = payload.get("action") if isinstance(payload, dict) else None
            is_reset_msg = msg_type in ("circuit_breaker.force_reset", "circuit_breaker.reset") or action in ("circuit_breaker.force_reset", "circuit_breaker.reset")

            if is_reset_msg:
                await self._handle_breaker_reset(msg)
                queue.task_done()
                continue

            # 1. Enforce Circuit Breaker
            if not self.circuit_breaker.allow_request():
                self._log_activity(
                    correlation_id=correlation_id,
                    direction="in",
                    status="rejected_circuit_open",
                    token_valid=False,
                    circuit_breaker="OPEN",
                )
                err_payload = {
                    "error": "Circuit breaker is OPEN. Try again later.",
                    "circuit_state": "OPEN",
                }
                # Non-blocking error response
                try:
                    await self.send_response(msg, err_payload)
                except Exception as ex:
                    logger.error(f"Failed to send circuit-open response: {ex}")
                queue.task_done()
                continue

            claims = None
            try:
                # 2. Token Authentication
                if not token:
                    raise InvalidToken("Missing security token.")

                # Extract permission requirement based on message type
                if msg_type == "response":
                    import jwt
                    try:
                        unverified_payload = jwt.decode(token, options={"verify_signature": False})
                        token_caps = unverified_payload.get("capabilities", [])
                        req_cap = token_caps[0] if token_caps else "response"
                    except Exception:
                        req_cap = "response"
                    claims = self.token_authority.verify_token(token, req_cap)
                else:
                    # Try msg_type first; fall back to any of the agent's own
                    # capabilities (e.g. storage.database grants system.backup).
                    _last_exc: Optional[Exception] = None
                    for _cap in [msg_type] + list(self.capabilities):
                        try:
                            claims = self.token_authority.verify_token(token, _cap)
                            _last_exc = None
                            break
                        except (InvalidToken, TokenExpired) as _exc:
                            _last_exc = _exc
                            claims = None
                    if claims is None and _last_exc is not None:
                        raise _last_exc

                if claims is None:
                    raise InvalidToken("Invalid claim authorization payload.")

                # Attach claims to message envelope
                if isinstance(msg, dict):
                    msg["claims"] = claims
                else:
                    msg.claims = claims

                # 3. JWT agent_id binding enforcement (Phase 13)
                token_agent_id = claims.get("agent_id")
                if token_agent_id is not None and token_agent_id != sender:
                    logger.warning(
                        f"Agent '{self.agent_id}': Token sender mismatch. "
                        f"Token issued for '{token_agent_id}' but message sender is '{sender}'. "
                        f"Rejecting message correlation_id={correlation_id}."
                    )
                    try:
                        await self.send_response(msg, {"error": "Token sender mismatch"})
                    except Exception:
                        pass
                    # NOTE: do NOT call queue.task_done() here — the finally block handles it.
                    raise ValueError("Token sender mismatch")

                # Intercept circuit breaker reset action/message type directly
                payload = msg.get("payload") if isinstance(msg, dict) else msg.payload
                action = payload.get("action") if payload else None
                if msg_type in ("circuit_breaker.force_reset", "circuit_breaker.reset") or action in ("circuit_breaker.force_reset", "circuit_breaker.reset"):
                    self.circuit_breaker.force_reset()
                    self.circuit_breaker.half_open()
                    self._degraded = False
                    logger.info(f"Agent '{self.agent_id}' circuit breaker force-reset and degraded flag cleared by bus message.")
                    await self.send_response(msg, {"status": "success", "message": "Circuit breaker force-reset complete."})
                    self._consecutive_token_failures = 0
                    self.circuit_breaker.record_success()
                    self._log_activity(
                        correlation_id=correlation_id,
                        direction="in",
                        status="success",
                        token_valid=True,
                        circuit_breaker=self.circuit_breaker.state,
                    )
                    continue

                # 4. Process Message
                await self.process(msg)

                # 5. Success State transitions
                _prev_cb_state = self.circuit_breaker.state
                self.circuit_breaker.record_success()
                self._consecutive_token_failures = 0
                if self._degraded:
                    self._degraded = False

                # Phase 13: Reconcile provisional wiki entries when CB closes
                if _prev_cb_state in ("OPEN", "HALF_OPEN") and self.circuit_breaker.state == "CLOSED":
                    try:
                        reconcile_provisional_writes(self.agent_id)
                    except Exception as _rec_err:
                        logger.warning(f"Agent '{self.agent_id}': reconcile_provisional_writes failed: {_rec_err}")

                    try:
                        async def publish_closed():
                            try:
                                targets = await self.bus.discover("interface.telegram")
                                for target in targets:
                                    token = self.token_authority.create_token(
                                        session_id=self.agent_id,
                                        capabilities=["interface.telegram", "circuit.breaker.closed"],
                                        lifespan=60,
                                        agent_id=self.agent_id
                                    )
                                    event_msg = {
                                        "sender": self.agent_id,
                                        "receiver": target,
                                        "correlation_id": f"cb-closed-{int(time.time())}",
                                        "token": token,
                                        "type": "circuit.breaker.closed",
                                        "payload": {"agent_id": self.agent_id}
                                    }
                                    await self.bus.send_message(target, event_msg)
                            except Exception:
                                pass
                        asyncio.create_task(publish_closed())
                    except Exception as _cb_err:
                        logger.warning(f"Failed to publish circuit.breaker.closed: {_cb_err}")

                self._log_activity(
                    correlation_id=correlation_id,
                    direction="in",
                    status="success",
                    token_valid=True,
                    circuit_breaker=self.circuit_breaker.state,
                )

            except Exception as e:
                # 5. Exception Handling & Self-Healing
                _prev_cb_state = self.circuit_breaker.state

                # Classify token/security failure
                is_token_failure = isinstance(e, (InvalidToken, TokenExpired)) or (isinstance(e, ValueError) and "Token sender mismatch" in str(e))
                if is_token_failure:
                    self._consecutive_token_failures += 1
                    if self._consecutive_token_failures > 5:
                        logger.critical(
                            f"Agent '{self.agent_id}' has received {self._consecutive_token_failures} "
                            f"consecutive token verification failures in a row!"
                        )
                    self._log_activity(
                        correlation_id=correlation_id,
                        direction="in",
                        status="failure_security",
                        token_valid=(claims is not None),
                        circuit_breaker=self.circuit_breaker.state,
                        error=str(e),
                    )
                    try:
                        await self.send_response(msg, {
                            "error": f"Agent error during processing: {str(e)}",
                            "error_type": type(e).__name__
                        })
                    except Exception:
                        pass
                    continue
                else:
                    self._consecutive_token_failures = 0
                    self.circuit_breaker.record_failure()
                    self._degraded = self.circuit_breaker.state == "OPEN"

                # If CB opened, publish circuit.breaker.open
                if _prev_cb_state != "OPEN" and self.circuit_breaker.state == "OPEN":
                    try:
                        async def publish_open():
                            try:
                                targets = await self.bus.discover("interface.telegram")
                                for target in targets:
                                    token = self.token_authority.create_token(
                                        session_id=self.agent_id,
                                        capabilities=["interface.telegram", "circuit.breaker.open"],
                                        lifespan=60,
                                        agent_id=self.agent_id
                                    )
                                    event_msg = {
                                        "sender": self.agent_id,
                                        "receiver": target,
                                        "correlation_id": f"cb-open-{int(time.time())}",
                                        "token": token,
                                        "type": "circuit.breaker.open",
                                        "payload": {
                                            "agent_id": self.agent_id,
                                            "recovery_timeout": self.circuit_breaker.recovery_timeout
                                        }
                                    }
                                    await self.bus.send_message(target, event_msg)
                            except Exception:
                                pass
                        asyncio.create_task(publish_open())
                    except Exception as _cb_err:
                        logger.warning(f"Failed to publish circuit.breaker.open: {_cb_err}")

                error_type = type(e).__name__
                # Scan knowledge wiki for self-healing suggestions
                wiki_entry = self._check_wiki(error_type)
                suggestion = (
                    wiki_entry["resolution"] if wiki_entry else "No known local fix. Pending human review."
                )

                # Append resolved error entry to filesystem wiki.md
                append_wiki_entry(
                    agent_id=self.agent_id,
                    entry={
                        "correlation_id": correlation_id,
                        "error_type": error_type,
                        "context": str(e),
                        "resolution": suggestion,
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "validation": "Pending manual validation",
                    },
                )

                err_payload = {
                    "error": f"Agent error during processing: {str(e)}",
                    "error_type": error_type,
                    "wiki_suggestion": suggestion,
                }
                try:
                    await self.send_response(msg, err_payload)
                except Exception as ex:
                    logger.error(f"Failed to send failure response: {ex}")

                self._log_activity(
                    correlation_id=correlation_id,
                    direction="in",
                    status="failure",
                    token_valid=(claims is not None),
                    circuit_breaker=self.circuit_breaker.state,
                    error=str(e),
                )
            finally:
                queue.task_done()

    def _cleanup_stale_wiki_entries(self) -> None:
        """Removes wiki entries older than 7 days that were generated by circuit breaker failures."""
        try:
            import re
            import datetime
            from aerovyu.core.config_loader import PROJECT_ROOT
            wiki_file = PROJECT_ROOT / "wiki" / self.agent_id / "wiki.md"
            if not wiki_file.exists():
                return

            with open(wiki_file, "r", encoding="utf-8") as f:
                content = f.read()

            header_pattern = re.compile(r"(^### \[ERROR_RESOLVED\].*$)", re.MULTILINE)
            parts = header_pattern.split(content)
            if len(parts) <= 1:
                return

            preamble = parts[0]
            entries_to_keep = []

            now_utc = datetime.datetime.now(datetime.timezone.utc)
            seven_days_ago = now_utc - datetime.timedelta(days=7)

            i = 1
            while i + 1 < len(parts):
                header = parts[i].strip()
                body = parts[i+1]
                
                timestamp_match = re.search(r"-\s+\*\*Timestamp:\*\*\s*(.+)$", body, re.MULTILINE)
                err_type_match = re.search(r"-\s+\*\*Error Type:\*\*\s*(.+)$", body, re.MULTILINE)
                context_match = re.search(r"-\s+\*\*Context:\*\*\s*(.+)$", body, re.MULTILINE)

                is_stale_cb_failure = False
                if timestamp_match and err_type_match:
                    ts_str = timestamp_match.group(1).strip()
                    err_type = err_type_match.group(1).strip()
                    context = context_match.group(1).strip() if context_match else ""

                    is_cb_err = (err_type == "InvalidToken" or "Unauthorized capability" in context)
                    if is_cb_err:
                        try:
                            ts_cleaned = ts_str.replace("Z", "+00:00")
                            entry_dt = datetime.datetime.fromisoformat(ts_cleaned)
                            if entry_dt < seven_days_ago:
                                is_stale_cb_failure = True
                        except Exception:
                            pass
                
                if not is_stale_cb_failure:
                    entries_to_keep.append(header + "\n" + body)
                i += 2

            if len(entries_to_keep) < (len(parts) - 1) // 2:
                rebuild_content = preamble.rstrip() + "\n\n" + "".join(entries_to_keep)
                from aerovyu.core.wiki_helper import acquire_wiki_lock, release_wiki_lock
                lock_acquired = acquire_wiki_lock(self.agent_id)
                try:
                    with open(wiki_file, "w", encoding="utf-8") as f:
                        f.write(rebuild_content)
                finally:
                    if lock_acquired:
                        release_wiki_lock(self.agent_id)
        except Exception as e:
            logger.warning(f"Error during stale wiki cleanup for agent '{self.agent_id}': {e}")

    async def _handle_breaker_reset(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else getattr(message, "payload", {})
        if not isinstance(payload, dict):
            payload = {}
        target = payload.get("agent_id") or payload.get("target_agent_id")
        if target != self.agent_id:
            return
        logger.info(f"Received force_reset for {self.agent_id}")
        self.circuit_breaker.force_reset()
        self.circuit_breaker.half_open()
        self._degraded = False
        self._consecutive_token_failures = 0
        try:
            await self.bus.publish("circuit_breaker.reset_ack", {"agent_id": self.agent_id, "status": "reset"})
        except Exception:
            pass
        try:
            await self.send_response(message, {
                "agent_id": self.agent_id,
                "status": "reset",
                "message": "Circuit breaker force-reset complete."
            })
        except Exception:
            pass
