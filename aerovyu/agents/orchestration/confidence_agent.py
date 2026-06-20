import asyncio
from typing import Dict, List, Any, Union, Optional
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message


class ConfidenceAgent(BaseAgent):
    """ConfidenceAgent manages per-agent reliability scoring and confidence updates across AeroVyu."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initializes the ConfidenceAgent."""
        super().__init__(agent_id, ["orchestrator.confidence"], bus, token_authority, wiki_index)
        self.trust_index: Dict[str, float] = {}
        self._decay_task: Optional[asyncio.Task] = None
        self.decay_interval = 60.0  # Decays every 60s, configurable in tests

    async def run(self) -> None:
        """Starts the background trust decay loop before entering primary queue listening."""
        self._decay_task = asyncio.create_task(self._decay_scores())
        try:
            await super().run()
        finally:
            if self._decay_task:
                self._decay_task.cancel()

    async def _decay_scores(self) -> None:
        """Background loop executing scoring decays toward the default trust anchor (0.5)."""
        # Wait until agent starts running to avoid premature loop exit
        while not self._running:
            await asyncio.sleep(0.05)

        while True:
            try:
                await asyncio.sleep(self.decay_interval)
            except asyncio.CancelledError:
                break

            if not self._running:
                break

            for agent, score in list(self.trust_index.items()):
                if score < 0.5:
                    self.trust_index[agent] = min(0.5, score + 0.01)
                elif score > 0.5:
                    self.trust_index[agent] = max(0.5, score - 0.01)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes query requests and updates trust scores."""
        msg_type = message.get("type") if isinstance(message, dict) else message.type
        payload = message.get("payload") if isinstance(message, dict) else message.payload

        if msg_type == "confidence.update":
            agent_target = payload.get("agent_id")
            score = payload.get("score")

            if agent_target is None or score is None:
                await self.send_response(message, {"status": "error", "error": "Missing 'agent_id' or 'score'"})
                return

            self.trust_index[agent_target] = float(score)
            await self.send_response(message, {"status": "updated"})

        elif msg_type == "confidence.query":
            agent_target = payload.get("agent_id")
            if agent_target is None:
                await self.send_response(message, {"status": "error", "error": "Missing 'agent_id'"})
                return

            score = self.trust_index.get(agent_target, 0.5)
            await self.send_response(
                message,
                {
                    "status": "success",
                    "agent_id": agent_target,
                    "score": score,
                },
            )
        else:
            await self.send_response(
                message,
                {"status": "error", "error": f"Unsupported message type: {msg_type}"},
            )
