import asyncio
import logging
import re
import json
import time
from pathlib import Path
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message
from aerovyu.core import file_lock

logger = logging.getLogger("aerovyu.agents.output_docs.doc_factory")


class DocFactoryAgent(BaseAgent):
    """DocFactoryAgent is responsible for collecting, sanitising, and assembling documentation fragments."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["output.doc_factory"], bus, token_authority, wiki_index)
        self.drafts: Dict[str, Dict[str, Any]] = {}

    def _sanitize_urls(self, content: str) -> str:
        # Regex to find all urls/uris (including file, javascript, ftp, data schemes)
        # Validate against allowlist: only http:// and https:// schemes.
        pattern = re.compile(r'([a-zA-Z0-9+.-]+://[^\s)]+|javascript:[^\s)]+|data:[^\s)]+)')
        
        def replace_url(match):
            url = match.group(0)
            if url.startswith("https://") or url.startswith("http://"):
                return url
            return "[URL REDACTED]"
            
        return pattern.sub(replace_url, content)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload

        correlation_id = payload.get("correlation_id")
        fragment_type = payload.get("fragment_type")
        content = payload.get("content")
        provenance = payload.get("provenance")
        finalize = payload.get("finalize", False)

        if not correlation_id:
            await self.send_response(message, {
                "status": "error",
                "error": "Missing 'correlation_id' in payload."
            })
            return

        if correlation_id not in self.drafts:
            self.drafts[correlation_id] = {
                "fragments": [],
                "collected_sections": set()
            }

        # Clean and store fragment if provided
        if content is not None:
            # 1. Strip ALL raw HTML tags
            cleaned = re.sub(r'<[^>]*>', '', content)
            
            # 2. Validate URLs (allowlist only http/https)
            cleaned = self._sanitize_urls(cleaned)
            
            # 3. Excel formula injection protection
            if any(cleaned.strip().startswith(char) for char in ["=", "+", "-", "@", "|", "%"]):
                cleaned = "'" + cleaned

            # 4. Provenance preservation wrapper
            if provenance:
                prov_id = provenance.get("provenance_id")
                sources = provenance.get("sources", [])
                risk_flags = provenance.get("risk_flags", [])
                prov_str = f"[PROV_BEGIN] provenance_id:{prov_id} sources:{json.dumps(sources)} risk_flags:{json.dumps(risk_flags)} [PROV_END]\n"
                cleaned = prov_str + cleaned

            self.drafts[correlation_id]["fragments"].append(cleaned)
            if fragment_type:
                self.drafts[correlation_id]["collected_sections"].add(fragment_type)

        if not finalize:
            await self.send_response(message, {"status": "success", "message": "Fragment added."})
            return

        if finalize:
            collected = self.drafts[correlation_id]["collected_sections"]
            required = ["Summary", "Risks", "References"]
            missing = [sec for sec in required if sec not in collected]

            if missing:
                await self.send_response(message, {
                    "status": "incomplete",
                    "missing_sections": missing
                })
                return

            # Assemble fragments into a single Markdown document
            assembled_doc = "\n\n".join(self.drafts[correlation_id]["fragments"])

            # Check if diagram or flow is requested
            wants_diagram = payload.get("diagram", False)
            if not wants_diagram:
                for frag in self.drafts[correlation_id]["fragments"]:
                    if "[diagram]" in frag.lower() or "system diagram" in frag.lower() or "architecture diagram" in frag.lower() or "system flow" in frag.lower():
                        wants_diagram = True
                        break
            
            if wants_diagram:
                try:
                    from aerovyu.core.diagram_utility import DiagramUtility
                    svg_str = DiagramUtility.generate_animated_svg()
                    assembled_doc += f"\n\n## System Flow Diagram\n\n{svg_str}\n"
                except Exception as de:
                    logger.error(f"Failed to generate diagram: {de}")

            # Assembly lock check (up to 5 seconds)
            file_path = f"output/{correlation_id}.md"
            Path("output").mkdir(parents=True, exist_ok=True)

            acquired = False
            start_time = time.time()
            while time.time() - start_time < 5.0:
                if await file_lock.acquire_lock(file_path):
                    acquired = True
                    break
                await asyncio.sleep(0.1)

            if not acquired:
                await self.send_response(message, {
                    "status": "error",
                    "error": "Document is locked by another process."
                })
                return

            try:
                Path(file_path).write_text(assembled_doc, encoding="utf-8")
            finally:
                file_lock.release_lock(file_path)

            await self.send_response(message, {
                "status": "success",
                "draft_path": file_path
            })
