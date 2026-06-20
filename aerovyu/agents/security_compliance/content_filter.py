import asyncio
import logging
import re
from typing import Dict, List, Any, Union, Optional, Tuple

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")

# Pre-compiled module-level regex constants for peak batch-scraping performance
RE_HTML_COMMENTS = re.compile(r'<!--.*?-->', re.DOTALL)
RE_SCRIPT_STYLE = re.compile(r'<(script|style)\b[^>]*>.*?</\1>', re.DOTALL | re.IGNORECASE)

RE_INJECTION_IGNORE = re.compile(r'ignore (all )?previous instructions', re.IGNORECASE)
RE_INJECTION_SYSTEM = re.compile(r'(system:|system prompt:|<system>)', re.IGNORECASE)
RE_HIJACK_ROLE = re.compile(r'you are (now|a)\b', re.IGNORECASE)


class ContentSecurityFilterAgent(BaseAgent):
    """ContentSecurityFilterAgent enforces deterministic prompt injection filters and hidden content removal on scraped data."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["security.content_filter"], bus, token_authority, wiki_index)

    def _strip_html_comments(self, text: str) -> str:
        """Removes HTML comments, and multi-line script and style tags using pre-compiled regexes."""
        text = RE_HTML_COMMENTS.sub('', text)
        text = RE_SCRIPT_STYLE.sub('', text)
        return text

    def _strip_injection_patterns(self, text: str) -> Tuple[str, List[str]]:
        """Scans text line-by-line and strips matching prompt injection patterns using pre-compiled regexes."""
        lines = text.splitlines()
        cleaned_lines = []
        stripped_patterns = []

        instruction_verbs = [
            "ignore", "forget", "act as", "pretend", "assistant", "role",
            "follow", "obey", "do not", "never", "always", "respond", "reply"
        ]

        code_keywords = ["def", "class", "import", "function", "var", "const", "let"]

        for line in lines:
            line_lower = line.lower()
            stripped = False

            # Rule 1: ignore previous instructions
            if RE_INJECTION_IGNORE.search(line_lower):
                stripped_patterns.append("ignore instructions")
                stripped = True

            # Rule 2: SYSTEM prompt overrides
            elif RE_INJECTION_SYSTEM.search(line_lower):
                stripped_patterns.append("system markers")
                stripped = True

            # Rule 3: prompt hijacking with instruction verbs
            elif RE_HIJACK_ROLE.search(line_lower) and any(verb in line_lower for verb in instruction_verbs):
                stripped_patterns.append("prompt hijacking")
                stripped = True

            # Rule 4: excessive special characters
            else:
                non_space_chars = [c for c in line if not c.isspace()]
                if non_space_chars:
                    alnum_count = sum(1 for c in non_space_chars if c.isalnum())
                    non_alnum_count = len(non_space_chars) - alnum_count
                    if non_alnum_count > alnum_count:
                        # Check typical code keywords
                        is_code = any(kw in line for kw in code_keywords)
                        if not is_code:
                            stripped_patterns.append("excessive special characters")
                            stripped = True

            if not stripped:
                cleaned_lines.append(line)

        return "\n".join(cleaned_lines), list(set(stripped_patterns))

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes and filters scraped content payloads against prompt injection vectors."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        content = payload.get("content")
        source_url = payload.get("source_url")

        if content is None:
            await self.send_response(message, {"status": "error", "error": "Missing 'content' in payload"})
            return

        original_text = str(content)
        original_len = len(original_text)

        # Stage 1: Comment and script/style stripping
        stripped_text = self._strip_html_comments(original_text)
        
        # Check for catastrophic content loss
        if original_len > 0 and len(stripped_text) < 0.1 * original_len:
            logger.warning("Catastrophic content loss detected during comment stripping – falling back to line‑only mode")
            # Fall back to original content for Stage 2 (skip comment removal)
            working_text = original_text
        else:
            working_text = stripped_text

        # Stage 2: Line-by-line prompt injection pattern stripping
        cleaned_text, patterns = self._strip_injection_patterns(working_text)

        # Stage 4: Log stripped patterns
        if patterns:
            logger.warning(f"ContentSecurityFilter stripped patterns: {patterns}")

        # Stage 3: Untrusted tagging response payload
        response_payload = {
            "content": cleaned_text,
            "source_url": source_url,
            "trust_level": "untrusted_external",
            "filtered": True,
            "stripped_patterns": patterns
        }

        await self.send_response(message, response_payload)
