import os
import time
import uuid
import sqlite3
import logging
import asyncio
import datetime
from typing import Dict, List, Any, Optional, Union

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message
from aerovyu.core.wiki_helper import append_wiki_entry

logger = logging.getLogger("aerovyu.agents.orchestration.error_catcher")


class ErrorCatcherAgent(BaseAgent):
    """passive observer agent that collects system errors and reports on request."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> None:
        # standard constructor with the standard capability orchestrator.error_catcher
        super().__init__(agent_id, ["orchestrator.error_catcher"], bus, token_authority, wiki_index)

        self.db_path = "data/error_catcher.db"
        self.alert_admin = True
        self.subscribers: Dict[str, List[str]] = {}
        self._last_recovery_time: Dict[str, float] = {}
        self._reset_history: Dict[str, List[float]] = {}

        # Ensure directory exists and initialize SQLite DB
        os.makedirs("data", exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        """Initializes the database schema."""
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS error_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    agent_id TEXT,
                    error_type TEXT,
                    correlation_id TEXT,
                    context TEXT,
                    resolved INTEGER DEFAULT 0
                )
            """)
            conn.commit()
        finally:
            conn.close()

    async def _daily_report_loop(self) -> None:
        """Generates and broadcasts error summary reports to Telegram admin every 24 hours."""
        while True:
            try:
                await asyncio.sleep(86400)  # Wait 24 hours
                report_md = self._generate_24h_report()
                await self._notify_admin(report_md)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"ErrorCatcherAgent daily report loop encountered error: {exc}")

    def _generate_24h_report(self) -> str:
        """Queries error log and builds a formatted Markdown report table of the last 24 hours."""
        now = datetime.datetime.now(datetime.timezone.utc)
        day_ago = now - datetime.timedelta(hours=24)
        day_ago_iso = day_ago.strftime("%Y-%m-%dT%H:%M:%SZ")

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.execute(
                """
                SELECT agent_id, error_type, count(*) as cnt, max(timestamp) as last_occurrence, min(resolved) as all_resolved
                FROM error_log
                WHERE timestamp >= ?
                GROUP BY agent_id, error_type
                """,
                (day_ago_iso,)
            )
            rows = cursor.fetchall()
        finally:
            conn.close()

        report_lines = ["# 🚨 AeroVyu Error Summary Report (Last 24 Hours)\n"]
        if not rows:
            report_lines.append("✅ No errors recorded in the last 24 hours.")
        else:
            report_lines.append("| Agent | Error Type | Count | Last Occurrence | Resolved |")
            report_lines.append("|---|---|---|---|---|")
            for r in rows:
                resolved_status = "✅ Yes" if r["all_resolved"] == 1 else "❌ No"
                report_lines.append(
                    f"| `{r['agent_id']}` | `{r['error_type']}` | {r['cnt']} | {r['last_occurrence']} | {resolved_status} |"
                )
        return "\n".join(report_lines)

    async def _notify_admin(self, text: str) -> None:
        """Sends an administrative broadcast message to agent-telegram."""
        targets = await self.bus.discover("interface.telegram")
        if not targets:
            return
        try:
            token = self.token_authority.create_token(
                self.agent_id, ["interface.telegram"], lifespan=60
            )
            await self.bus.send_message(
                targets[0],
                {
                    "sender": self.agent_id,
                    "receiver": targets[0],
                    "correlation_id": f"errcatch-notify-{uuid.uuid4()}",
                    "token": token,
                    "type": "telegram.notify",
                    "payload": {"text": text},
                },
            )
        except Exception as exc:
            logger.warning(f"ErrorCatcherAgent failed to notify admin: {exc}")

    async def _notify_subscribers(self, error_type: str, failing_agent: str, context: str) -> None:
        """Notifies registered subscriber agents of a specific error type event."""
        sub_list = self.subscribers.get(error_type, [])
        if not sub_list:
            return

        for sub in sub_list:
            try:
                # Discover capability of recipient agent dynamically
                token = self.token_authority.create_token(
                    self.agent_id, ["orchestrator.notify"], lifespan=60
                )
                await self.bus.send_message(
                    sub,
                    {
                        "sender": self.agent_id,
                        "receiver": sub,
                        "correlation_id": f"errcatch-sub-{uuid.uuid4()}",
                        "token": token,
                        "type": "error.notify",
                        "payload": {
                            "error_type": error_type,
                            "agent_id": failing_agent,
                            "context": context,
                        },
                    },
                )
            except Exception as exc:
                logger.warning(f"ErrorCatcherAgent failed to notify subscriber '{sub}': {exc}")

    async def run(self) -> None:
        """Starts the agent loop and registers daily report loop background task."""
        asyncio.create_task(self._daily_report_loop(), name="error-catcher-daily-report")
        await super().run()

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        msg_type = message.get("type") if isinstance(message, dict) else message.type

        action = None
        if payload:
            action = payload.get("action")

        router_action = action or msg_type

        # ── 1. circuit.breaker.open ──────────────────────────────────────────
        if router_action == "circuit.breaker.open" or msg_type == "circuit.breaker.open":
            failing_agent = (payload or {}).get("agent_id", "unknown")
            now_ts = time.time()
            
            # Evict timestamps older than 1 hour (3600 seconds)
            history = self._reset_history.setdefault(failing_agent, [])
            one_hour_ago = now_ts - 3600.0
            history = [t for t in history if t >= one_hour_ago]
            self._reset_history[failing_agent] = history
            
            if len(history) >= 1:
                # Limit reached (already did an auto-reset within the last 60 minutes) - DO NOT AUTO-RESET
                logger.critical(f"Agent {failing_agent} keeps failing. Auto-reset limit reached (max 1/hr). Manual intervention required.")
                await self._notify_admin(f"🚨 Agent {failing_agent} keeps failing. Manual intervention required.")
                
                # Publish alert.agent_stuck to the bus for UI and Telegram
                receivers = []
                for cap in ["ui.web", "interface.telegram"]:
                    r_agents = await self.bus.discover(cap)
                    receivers.extend(r_agents)
                for receiver in set(receivers):
                    try:
                        token = self.token_authority.create_token(
                            session_id=self.agent_id,
                            capabilities=[receiver.split("-")[-1] if "-" in receiver else receiver],
                            lifespan=60,
                            agent_id=self.agent_id
                        )
                        await self.bus.send_message(receiver, {
                            "sender": self.agent_id,
                            "receiver": receiver,
                            "correlation_id": f"agent-stuck-{uuid.uuid4()}",
                            "token": token,
                            "type": "alert.agent_stuck",
                            "payload": {"agent_id": failing_agent}
                        })
                    except Exception as exc:
                        logger.error(f"Failed to send alert.agent_stuck: {exc}")
            else:
                # Reset as before and log the timestamp
                logger.warning(f"Circuit breaker opened for {failing_agent}. Auto-resetting breaker.")
                self._reset_history[failing_agent].append(now_ts)
                
                import aerovyu.core.system_state as ss
                agent_instance = ss.agents.get(failing_agent)
                if agent_instance:
                    agent_instance.circuit_breaker.force_reset()
                    agent_instance.circuit_breaker.half_open()
                    agent_instance._degraded = False
                    
                    # Send force reset message via bus to the agent itself
                    token = self.token_authority.create_token(
                        self.agent_id, ["circuit_breaker.force_reset"], lifespan=60, agent_id=self.agent_id
                    )
                    async def send_reset():
                        try:
                            await self.bus.send_message(
                                failing_agent,
                                {
                                    "sender": self.agent_id,
                                    "receiver": failing_agent,
                                    "correlation_id": f"auto-reset-{uuid.uuid4()}",
                                    "token": token,
                                    "type": "circuit_breaker.force_reset",
                                    "payload": {"action": "circuit_breaker.force_reset"},
                                }
                            )
                        except Exception as exc:
                            logger.error(f"ErrorCatcherAgent failed to send force reset to {failing_agent}: {exc}")
                    asyncio.create_task(send_reset())

            corr_id = message.get("correlation_id") if isinstance(message, dict) else getattr(message, "correlation_id", "unknown")
            context = (payload or {}).get("context") or "Circuit breaker opened."
            timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            # Log to SQLite DB
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO error_log (timestamp, agent_id, error_type, correlation_id, context, resolved) VALUES (?, ?, ?, ?, ?, 0)",
                    (timestamp, failing_agent, "CircuitBreakerOpen", corr_id, context),
                )
                conn.commit()
            finally:
                conn.close()

            # Append wiki entry (writes to own wiki with related_agents pointing to the failing agent)
            append_wiki_entry(
                agent_id=self.agent_id,
                entry={
                    "correlation_id": corr_id,
                    "error_type": "CircuitBreakerOpen",
                    "context": f"Agent {failing_agent} circuit breaker opened. Context: {context}",
                    "resolution": "Pending recovery",
                    "timestamp": timestamp,
                    "validation": "Pending manual validation",
                    "related_agents": [failing_agent],
                },
            )

            # Notify admin if alerts enabled
            if self.alert_admin:
                await self._notify_admin(f"⚠️ Circuit Breaker OPEN: {failing_agent}")

            # Notify subscribers
            await self._notify_subscribers("circuit_breaker", failing_agent, context)

        # ── 2. circuit.breaker.closed ────────────────────────────────────────
        elif router_action == "circuit.breaker.closed" or msg_type == "circuit.breaker.closed":
            recovering_agent = (payload or {}).get("agent_id", "unknown")
            self._last_recovery_time[recovering_agent] = time.time()
            corr_id = message.get("correlation_id") if isinstance(message, dict) else getattr(message, "correlation_id", "unknown")
            timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            # Update DB logs
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "UPDATE error_log SET resolved = 1 WHERE agent_id = ? AND error_type = ? AND resolved = 0",
                    (recovering_agent, "CircuitBreakerOpen"),
                )
                conn.commit()
            finally:
                conn.close()

            # Append wiki entry
            append_wiki_entry(
                agent_id=self.agent_id,
                entry={
                    "correlation_id": corr_id,
                    "error_type": "CircuitBreakerClosed",
                    "context": f"Agent {recovering_agent} circuit breaker closed.",
                    "resolution": "Recovered",
                    "timestamp": timestamp,
                    "validation": "Self-healed",
                    "related_agents": [recovering_agent],
                },
            )

            # Notify admin if alerts enabled
            if self.alert_admin:
                await self._notify_admin(f"✅ Circuit Breaker CLOSED: {recovering_agent}")

        # ── 3. error.report ──────────────────────────────────────────────────
        elif router_action == "error.report":
            report_md = self._generate_24h_report()
            await self.send_response(message, {"status": "success", "report": report_md})

        # ── 4. error.subscribe ───────────────────────────────────────────────
        elif router_action == "error.subscribe":
            sub_agent = message.get("sender") if isinstance(message, dict) else getattr(message, "sender", "unknown")
            error_type = (payload or {}).get("error_type")
            if not error_type:
                await self.send_response(message, {"status": "error", "error": "Missing 'error_type' in payload"})
                return

            self.subscribers.setdefault(error_type, []).append(sub_agent)
            await self.send_response(message, {"status": "subscribed"})

        # ── 5. error.unsubscribe ─────────────────────────────────────────────
        elif router_action == "error.unsubscribe":
            sub_agent = message.get("sender") if isinstance(message, dict) else getattr(message, "sender", "unknown")
            error_type = (payload or {}).get("error_type")
            if not error_type:
                await self.send_response(message, {"status": "error", "error": "Missing 'error_type' in payload"})
                return

            if error_type in self.subscribers and sub_agent in self.subscribers[error_type]:
                self.subscribers[error_type].remove(sub_agent)
            await self.send_response(message, {"status": "unsubscribed"})

        # ── 6. circuit_breaker.force_reset ───────────────────────────────────
        elif router_action == "circuit_breaker.force_reset":
            target_agent_id = (payload or {}).get("target_agent_id")
            is_admin_override = bool((payload or {}).get("override", False))

            if not target_agent_id:
                await self.send_response(message, {"status": "error", "error": "Missing 'target_agent_id' in payload"})
                return

            import aerovyu.core.system_state as ss
            agent_instance = ss.agents.get(target_agent_id)
            if not agent_instance:
                await self.send_response(message, {"status": "error", "error": f"Agent '{target_agent_id}' not found in registry"})
                return

            if is_admin_override:
                # Admin override: bypass 1-hour limit, reset immediately
                logger.warning(f"Admin override reset for {target_agent_id}: bypassing auto-reset cooldown.")
                self._reset_history[target_agent_id] = []  # Clear history so normal auto-reset can work again

            agent_instance.circuit_breaker.force_reset()
            agent_instance.circuit_breaker.half_open()
            agent_instance._degraded = False

            # Update DB logs to resolve existing failures
            timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "UPDATE error_log SET resolved = 1 WHERE agent_id = ? AND error_type = ? AND resolved = 0",
                    (target_agent_id, "CircuitBreakerOpen"),
                )
                conn.commit()
            finally:
                conn.close()

            # Append wiki entry
            reset_type = "Admin Override Force Reset" if is_admin_override else "Admin Force Reset"
            append_wiki_entry(
                agent_id=self.agent_id,
                entry={
                    "correlation_id": message.get("correlation_id") if isinstance(message, dict) else getattr(message, "correlation_id", "unknown"),
                    "error_type": "CircuitBreakerForceReset",
                    "context": f"Agent {target_agent_id} circuit breaker force-reset by admin. Override={is_admin_override}",
                    "resolution": reset_type,
                    "timestamp": timestamp,
                    "validation": "Manually Reset",
                    "related_agents": [target_agent_id],
                },
            )

            # Publish circuit.breaker.closed notification
            try:
                async def publish_closed():
                    try:
                        targets = await self.bus.discover("interface.telegram")
                        for target in targets:
                            token = self.token_authority.create_token(
                                session_id=target_agent_id,
                                capabilities=["interface.telegram", "circuit.breaker.closed"],
                                lifespan=60,
                                agent_id=target_agent_id
                            )
                            event_msg = {
                                "sender": target_agent_id,
                                "receiver": target,
                                "correlation_id": f"cb-closed-{int(time.time())}",
                                "token": token,
                                "type": "circuit.breaker.closed",
                                "payload": {"agent_id": target_agent_id}
                            }
                            await self.bus.send_message(target, event_msg)
                    except Exception:
                        pass
                asyncio.create_task(publish_closed())
            except Exception:
                pass

            override_note = " (Admin override bypass applied)" if is_admin_override else ""
            await self.send_response(message, {"status": "success", "message": f"Circuit breaker for agent '{target_agent_id}' has been force-reset.{override_note}"})

        else:
            await self.send_response(message, {"status": "error", "error": f"Unknown action/message type: {router_action}"})

