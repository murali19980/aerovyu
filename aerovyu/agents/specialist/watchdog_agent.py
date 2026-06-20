import os
import time
import asyncio
import logging
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.specialist")


class WatchdogAgent(BaseAgent):
    """WatchdogAgent monitors execution metrics and coordinates graceful recovery and shutdown workflows."""

    def __init__(self, agent_id: str, bus: Any, token_authority: Any, wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None):
        super().__init__(agent_id, ["specialist.watchdog"], bus, token_authority, wiki_index)
        self.monitored_tasks = {}  # monitoring_id -> {agent_id, start_time, timeout, status}
        self.protected_agents = os.environ.get("AEROVYU_PROTECTED_AGENTS", "agent-database,agent-token-authority").split(",")
        self._monitor_task = None

    async def run(self) -> None:
        self._monitor_task = asyncio.create_task(self._monitor_loop())
        try:
            await super().run()
        finally:
            if self._monitor_task:
                self._monitor_task.cancel()
                try:
                    await self._monitor_task
                except asyncio.CancelledError:
                    pass

    async def _monitor_loop(self) -> None:
        try:
            while self._running:
                await asyncio.sleep(60.0)
                now = time.time()
                for monitoring_id, task in list(self.monitored_tasks.items()):
                    if task["status"] != "running":
                        continue
                    
                    elapsed = now - task["start_time"]
                    timeout = task["timeout"]
                    agent_id = task["agent_id"]

                    if elapsed > 2 * timeout:
                        # Exceeded 2x timeout - attempt kill
                        logger.critical(f"Task '{monitoring_id}' exceeded 2x timeout ({elapsed:.1f}s > {2*timeout}s). Dispatching force kill alert.")
                        try:
                            # Try to send kill signal
                            token = self.token_authority.create_token(self.agent_id, ["specialist.watchdog"], lifespan=30)
                            kill_msg = {
                                "sender": self.agent_id,
                                "receiver": agent_id,
                                "correlation_id": f"watchdog-kill-{monitoring_id}",
                                "token": token,
                                "type": "system.kill",
                                "payload": {"agent_id": agent_id, "monitoring_id": monitoring_id}
                            }
                            await self.bus.send_message(agent_id, kill_msg)
                            task["status"] = "force_killed"
                        except Exception as e:
                            logger.error(f"Failed to route force kill signal to {agent_id}: {e}")
                    elif elapsed > timeout:
                        # Exceeded 1x timeout - publish warning
                        logger.warning(f"Task '{monitoring_id}' running on {agent_id} has exceeded allotted timeout ({elapsed:.1f}s > {timeout}s).")
                        try:
                            token = self.token_authority.create_token(self.agent_id, ["specialist.watchdog"], lifespan=30)
                            alert_msg = {
                                "sender": self.agent_id,
                                "receiver": "agent-auditor",
                                "correlation_id": f"watchdog-warn-{monitoring_id}",
                                "token": token,
                                "type": "audit.record",
                                "payload": {
                                    "agent_id": agent_id,
                                    "response_time": elapsed,
                                    "status": "warning",
                                    "event": "timeout_warning",
                                    "monitoring_id": monitoring_id
                                }
                            }
                            await self.bus.send_message("agent-auditor", alert_msg)
                        except Exception as e:
                            logger.error(f"Failed to publish timeout warning to Auditor: {e}")
        except asyncio.CancelledError:
            logger.info("Watchdog monitoring loop cleanly stopped.")

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        if not payload:
            await self.send_response(message, {"status": "error", "error": "Missing payload."})
            return

        action = payload.get("action")
        if action == "monitor":
            await self._handle_monitor(message, payload)
        elif action == "kill_task":
            await self._handle_kill_task(message, payload)
        elif action == "status":
            await self._handle_status(message, payload)
        else:
            await self.send_response(message, {"status": "error", "error": f"Unknown action: {action}"})

    async def _handle_monitor(self, message: Any, payload: Dict[str, Any]) -> None:
        agent_id = payload.get("agent_id")
        task_id = payload.get("task_id")
        timeout = payload.get("timeout_seconds", 300)

        if not agent_id or not task_id:
            await self.send_response(message, {"status": "error", "error": "Missing 'agent_id' or 'task_id'."})
            return

        self.monitored_tasks[task_id] = {
            "agent_id": agent_id,
            "start_time": time.time(),
            "timeout": timeout,
            "status": "running"
        }

        await self.send_response(message, {
            "status": "monitoring",
            "monitoring_id": task_id
        })

    async def _handle_kill_task(self, message: Any, payload: Dict[str, Any]) -> None:
        agent_id = payload.get("agent_id")

        if not agent_id:
            await self.send_response(message, {"status": "error", "error": "Missing 'agent_id'."})
            return

        # Safeguard - Protected agents checks
        if agent_id in self.protected_agents:
            await self.send_response(message, {
                "status": "error",
                "error": "Agent is protected and cannot be killed.",
                "feedback": {
                    "confidence": 1.0,
                    "notes": f"Rejected kill instruction on protected agent: {agent_id}",
                    "warnings": ["Protected services are immutable."]
                }
            })
            return

        # Dispatch kill signal via bus
        try:
            token = self.token_authority.create_token(self.agent_id, ["specialist.watchdog"], lifespan=30)
            kill_msg = {
                "sender": self.agent_id,
                "receiver": agent_id,
                "correlation_id": f"watchdog-manual-kill-{agent_id}",
                "token": token,
                "type": "system.kill",
                "payload": {"agent_id": agent_id}
            }
            await self.bus.send_message(agent_id, kill_msg)
        except Exception as e:
            logger.error(f"Failed to publish system.kill to {agent_id}: {e}")

        await self.send_response(message, {
            "status": "kill_signal_sent",
            "agent_id": agent_id,
            "feedback": {
                "confidence": 0.95,
                "notes": f"Routed system.kill to target agent: {agent_id}",
                "warnings": ["Waiting 5 seconds for target recovery/shutdown."]
            }
        })

    async def _handle_status(self, message: Any, payload: Dict[str, Any]) -> None:
        await self.send_response(message, {
            "status": "success",
            "monitored_tasks": self.monitored_tasks,
            "feedback": {
                "confidence": 1.0,
                "notes": f"Retrieved execution status on {len(self.monitored_tasks)} monitored tasks.",
                "warnings": []
            }
        })
