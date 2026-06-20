import logging
from typing import Dict, List, Any, Union
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.orchestration.health_bot")


class HealthBotAgent(BaseAgent):
    """HealthBotAgent responds to health query pings to monitor core loop viability."""

    def __init__(self, agent_id: str, bus: Any, token_authority: Any, wiki_index: Any = None):
        super().__init__(agent_id, ["orchestrator.health"], bus, token_authority, wiki_index)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        if not payload:
            await self.send_response(message, {"status": "error", "error": "Missing payload"})
            return

        action = payload.get("action")
        if action == "ping":
            await self.send_response(message, {"status": "ok", "agent_id": self.agent_id})
        else:
            await self.send_response(message, {"status": "error", "error": f"Unknown action: {action}"})
