import json
from html.parser import HTMLParser
from typing import Dict, List, Any, Union, Optional, Tuple
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message


class PurifyingHTMLParser(HTMLParser):
    """Custom standard library HTML parser to purify HTML structure and extract structured metadata."""

    def __init__(self):
        super().__init__()
        self.cleaned_segments: List[str] = []
        self.jsonld_blocks: List[Any] = []
        self.meta_description: str = ""
        self.headings: List[Dict[str, str]] = []

        self.in_script = False
        self.in_style = False
        self.current_jsonld = False
        self.current_heading_tag: Optional[str] = None

        self.in_ignored_element = False
        self.ignored_depth = 0

        # Exact ad networks keywords to filter out (not simple substrings)
        self.ignored_patterns = {
            "ad-sense",
            "doubleclick",
            "sponsored",
            "google-ad",
            "fb-ad",
            "advertisement",
        }

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, str]]) -> None:
        attrs_dict = dict(attrs)

        # 1. Capture script and style states
        if tag == "script":
            self.in_script = True
            if attrs_dict.get("type") == "application/ld+json":
                self.current_jsonld = True
            return
        if tag == "style":
            self.in_style = True
            return

        # 2. Capture metadata description
        if tag == "meta":
            if attrs_dict.get("name") == "description" or attrs_dict.get("property") == "og:description":
                self.meta_description = attrs_dict.get("content", "")
            return

        # 3. Track ad blocks
        class_val = attrs_dict.get("class", "")
        id_val = attrs_dict.get("id", "")

        # Split multiple classes and verify exact matches
        classes = set(class_val.split())
        is_ad = id_val in self.ignored_patterns or not classes.isdisjoint(self.ignored_patterns)

        if is_ad or self.in_ignored_element:
            self.in_ignored_element = True
            self.ignored_depth += 1
            return

        # 4. Handle Heading Tags
        if tag in ["h1", "h2", "h3", "h4", "h5", "h6"]:
            self.current_heading_tag = tag

        # Preserve structural elements (lists, tables, elements with microdata)
        has_microdata = "itemprop" in attrs_dict or "itemscope" in attrs_dict
        if tag in ["table", "tr", "td", "ul", "ol", "li"] or has_microdata:
            # We can mark boundary tokens
            self.cleaned_segments.append(f"[{tag.upper()}]")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.in_script = False
            self.current_jsonld = False
            return
        if tag == "style":
            self.in_style = False
            return

        if self.in_ignored_element:
            self.ignored_depth -= 1
            if self.ignored_depth <= 0:
                self.in_ignored_element = False
            return

        if tag in ["h1", "h2", "h3", "h4", "h5", "h6"]:
            self.current_heading_tag = None

        if tag in ["table", "tr", "td", "ul", "ol", "li"]:
            self.cleaned_segments.append(f"[/{tag.upper()}]")

    def handle_data(self, data: str) -> None:
        if self.in_style:
            return

        if self.in_script:
            if self.current_jsonld:
                # Capture LD-JSON schema blocks
                clean_data = data.strip()
                if clean_data:
                    try:
                        self.jsonld_blocks.append(json.loads(clean_data))
                    except Exception:
                        self.jsonld_blocks.append(clean_data)
            return

        if self.in_ignored_element:
            return

        text = data.strip()
        if text:
            if self.current_heading_tag:
                self.headings.append({"tag": self.current_heading_tag, "text": text})
            self.cleaned_segments.append(text)


class ContextCleanserAgent(BaseAgent):
    """ContextCleanserAgent purifies raw HTML text, removing ads, style and scripts."""

    def __init__(self, agent_id: str, bus: Any, token_authority: Any, wiki_index: Any = None):
        """Initializes the ContextCleanserAgent."""
        super().__init__(agent_id, ["data.cleanse"], bus, token_authority, wiki_index)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Strips scripts, styles, ad networks, and extracts headings and JSON-LD trees."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        raw_html = payload.get("raw_html")
        raw_text = payload.get("raw_text")

        if not raw_html and not raw_text:
            await self.send_response(
                message,
                {"status": "error", "error": "Missing 'raw_html' or 'raw_text' in payload"},
            )
            return

        # HTML parsing branch
        if raw_html:
            parser = PurifyingHTMLParser()
            try:
                parser.feed(raw_html)
                cleaned = " ".join(parser.cleaned_segments)

                extracted = {
                    "jsonld": parser.jsonld_blocks,
                    "meta_description": parser.meta_description,
                    "headings": parser.headings,
                }

                await self.send_response(
                    message,
                    {
                        "status": "success",
                        "cleaned_text": cleaned,
                        "structured_data": extracted,
                    },
                )
                return
            except Exception as e:
                await self.send_response(
                    message,
                    {"status": "error", "error": f"HTML cleansing failed: {e}"},
                )
                return

        # Plain text fallback branch
        await self.send_response(
            message,
            {
                "status": "success",
                "cleaned_text": raw_text,
                "structured_data": {},
            },
        )
