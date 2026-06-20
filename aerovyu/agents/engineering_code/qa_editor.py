import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.qa_editor")


class QAEditor(BaseAgent):
    """QAEditor handles deterministic style and safety checks, revision capping, and technical document polishing."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["engineering.qa"], bus, token_authority, wiki_index)
        self.ollama_worker = ollama_worker

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes document draft review tasks, executing checks, revision count controls, and LLM editing."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload

        correlation_id = payload.get("correlation_id")
        draft_path = payload.get("draft_path")
        revision_count = payload.get("revision_count", 0)
        force_approve = payload.get("force_approve", False)

        if not correlation_id or not draft_path:
            await self.send_response(message, {
                "status": "error",
                "error": "Missing 'correlation_id' or 'draft_path' in payload."
            })
            return

        # Safeguard – Force approve
        if force_approve:
            await self.send_response(message, {
                "status": "approved",
                "method": "force_approve"
            })
            return

        draft_file = Path(draft_path)
        if not draft_file.exists():
            await self.send_response(message, {"status": "error", "error": f"Draft file '{draft_path}' not found."})
            return

        try:
            content = draft_file.read_text(encoding="utf-8")
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Failed to read draft file: {e}"})
            return

        content_lower = content.lower()

        # Deterministic check 1: Required sections (Summary, Risks, References)
        has_summary = "summary" in content_lower
        has_risks = "risks" in content_lower
        has_references = "references" in content_lower

        if not (has_summary and has_risks and has_references):
            missing = []
            if not has_summary: missing.append("Summary")
            if not has_risks: missing.append("Risks")
            if not has_references: missing.append("References")
            await self.send_response(message, {
                "status": "reject",
                "error": f"Missing required sections: {', '.join(missing)}",
                "revision_count": revision_count
            })
            return

        # Deterministic check 2: Line width cap of 80 characters
        lines = content.splitlines()
        long_lines = [i + 1 for i, line in enumerate(lines) if len(line) > 80]
        if long_lines:
            await self.send_response(message, {
                "status": "reject",
                "error": f"Line length exceeds 80 characters at lines: {long_lines}",
                "revision_count": revision_count
            })
            return

        # Deterministic check 3: Prohibited keywords
        full_text_lower = content.lower()
        prohibited_keywords = ["guaranteed", "perfect", "revolutionary", "ai-powered", "ai‑powered"]
        found_keywords = [kw for kw in prohibited_keywords if kw in full_text_lower]
        if found_keywords:
            await self.send_response(message, {
                "status": "reject",
                "error": f"Prohibited keywords found: {found_keywords}",
                "revision_count": revision_count
            })
            return

        # Safeguard – Max revisions ceiling check
        if revision_count >= 3:
            await self.send_response(message, {
                "status": "reject",
                "error": "Max revisions reached. Use force_approve to bypass.",
                "human_review_required": True,
                "revision_count": revision_count
            })
            return

        # Pass to OllamaWorker for style and coherence review
        system_prompt = (
            "You are a professional technical editor. Polish the user's technical document for style, tone, and coherence. "
            "Do not change the technical meaning. Maintain all required sections. Return ONLY the polished document, "
            "no descriptions, no markdown code blocks."
        )

        try:
            res = await self.ollama_worker.enqueue(system_prompt, content, timeout=30.0)
        except TypeError:
            res = await self.ollama_worker.enqueue(system_prompt, content)

        polished_text = res.get("content", "")

        # Strip markdown fences if generated
        if polished_text.startswith("```"):
            if polished_text.startswith("```markdown"):
                polished_text = polished_text[11:]
            else:
                polished_text = polished_text[3:]
        if polished_text.endswith("```"):
            polished_text = polished_text[:-3]
        polished_text = polished_text.strip()

        # Save polished draft to output/ folder
        output_dir = Path("output")
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"{correlation_id}_rev{revision_count+1}.md"

        try:
            output_path.write_text(polished_text, encoding="utf-8")
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Failed to save polished file: {e}"})
            return

        # Success response
        await self.send_response(message, {
            "status": "success",
            "revised_path": str(output_path),
            "revision_count": revision_count + 1
        })
