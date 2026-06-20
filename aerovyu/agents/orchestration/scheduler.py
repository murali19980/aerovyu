import asyncio
import time
from typing import Dict, List, Any, Union, Optional
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message


class SchedulerAgent(BaseAgent):
    """SchedulerAgent tracks cron-style task intervals and dispatches periodic schedules."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initializes the SchedulerAgent."""
        super().__init__(agent_id, ["orchestrator.schedule"], bus, token_authority, wiki_index)
        self.scheduled_tasks: Dict[str, Dict[str, Any]] = {}
        self._tick_task: Optional[asyncio.Task] = None
        self.tick_interval = 1.0  # Polling speed in seconds, overrideable in tests

    async def run(self) -> None:
        """Starts background tick polling before initiating queue listener."""
        self._tick_task = asyncio.create_task(self._tick())
        try:
            await super().run()
        finally:
            if self._tick_task:
                self._tick_task.cancel()

    async def _tick(self) -> None:
        """Sequential clock check loop dispatching messages at registered intervals."""
        # Wait until agent starts running to avoid premature loop exit
        while not self._running:
            await asyncio.sleep(0.05)

        while True:
            try:
                await asyncio.sleep(self.tick_interval)
            except asyncio.CancelledError:
                break

            if not self._running:
                break

            now = time.time()
            for task_id, task in list(self.scheduled_tasks.items()):
                elapsed = now - task["last_run"]
                if elapsed >= task["interval"]:
                    receiver = task["receiver"]
                    template = task["message_template"].copy()

                    # Guarantee required envelope fields
                    template["sender"] = self.agent_id
                    template["receiver"] = receiver
                    template["correlation_id"] = f"sched-{task_id}-{int(now)}"

                    # Create standard token for step routing
                    msg_type = template.get("type", "scheduled.event")
                    template["type"] = msg_type
                    token = self.token_authority.create_token(
                        session_id=self.agent_id,
                        capabilities=[msg_type],
                        lifespan=60,
                    )
                    template["token"] = token
                    template.setdefault("payload", {})

                    try:
                        # Send scheduled message via bus
                        await self.bus.send_message(receiver, template)
                    except Exception:
                        pass  # Silent fallback if target agent is unregistered

                    task["last_run"] = now

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes query requests to add new periodic schedules."""
        msg_type = message.get("type") if isinstance(message, dict) else message.type
        payload = message.get("payload") if isinstance(message, dict) else message.payload

        if msg_type == "schedule.add":
            task_id = payload.get("task_id")
            interval_seconds = payload.get("interval_seconds")
            receiver = payload.get("receiver")
            message_template = payload.get("message_template")

            if not all([task_id, interval_seconds, receiver, message_template]):
                await self.send_response(
                    message,
                    {
                        "status": "error",
                        "error": "Missing required fields in payload (task_id, interval_seconds, receiver, message_template)",
                    },
                )
                return

            self.scheduled_tasks[task_id] = {
                "interval": float(interval_seconds),
                "receiver": receiver,
                "message_template": dict(message_template),
                "last_run": time.time(),  # Count elapsed seconds from registration
            }

            await self.send_response(message, {"status": "scheduled"})
        else:
            await self.send_response(
                message,
                {"status": "error", "error": f"Unsupported message type: {msg_type}"},
            )
