import asyncio
import logging
import os
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.frontend_advisor")


class FrontendAdvisor(BaseAgent):
    """FrontendAdvisor provides UI/UX suggestions, HTML/CSS/JS snippets, and screenshot analysis suggestions with security guardrails."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["engineering.frontend"], bus, token_authority, wiki_index)
        self.ollama_worker = ollama_worker

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes frontend queries, runs LLM suggestions, and ensures a mandatory safety disclaimer is present."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload

        query = payload.get("query")
        screenshot_description = payload.get("screenshot_description")

        if not query:
            await self.send_response(message, {"status": "error", "error": "Missing 'query' in payload."})
            return

        # Prepare user query context
        user_prompt = query
        if screenshot_description:
            user_prompt = f"[Screenshot context: {screenshot_description}]\n{query}"

        # Safeguard – Mandatory system prompt disclaimer
        system_prompt = (
            "You are a UI/UX advisor. Provide helpful suggestions and code snippets. "
            "Every response MUST end with: '⚠️ This is AI-generated code. Review for security before deploying. "
            "Do not use inline JavaScript for authentication.'"
        )

        try:
            res = await self.ollama_worker.enqueue(system_prompt, user_prompt, timeout=30.0)
        except TypeError:
            res = await self.ollama_worker.enqueue(system_prompt, user_prompt)

        advice_text = res.get("content", "")

        if not advice_text or not advice_text.strip():
            await self.send_response(message, {
                "status": "error",
                "error": "LLM returned empty response. Please retry."
            })
            return

        # Verify safety disclaimer exists
        disclaimer = "⚠️ This is AI-generated code. Review for security before deploying. Do not use inline JavaScript for authentication."
        disclaimer_stripped = "Do not use inline JavaScript for authentication"

        if disclaimer_stripped not in advice_text:
            advice_text = advice_text.strip() + f"\n\n{disclaimer}"

        # Success response
        await self.send_response(message, {
            "status": "success",
            "advice": advice_text
        })
