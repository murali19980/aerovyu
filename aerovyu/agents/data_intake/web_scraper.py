import asyncio
import ipaddress
import logging
import socket
import urllib.parse
import urllib.request
import uuid
import random
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from typing import Dict, List, Any, Union, Optional, Tuple

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")


class ArticleTextParser(HTMLParser):
    """Lightweight standard library HTML parser to extract clean article text.
    Prioritizes paragraph elements and falls back to non-boilerplate content.
    """
    def __init__(self):
        super().__init__()
        self.text_content = []
        self.in_p = False
        self.in_title = False
        self.title_text = ""
        self.current_data = []
        # Structural/Boilerplate tags to ignore entirely
        self.ignore_tags = {"script", "style", "header", "footer", "nav", "aside", "iframe", "noscript"}
        self.ignore_depth = 0
        self.all_text = []

    def handle_starttag(self, tag, attrs):
        if tag in self.ignore_tags:
            self.ignore_depth += 1
        if tag == "p":
            self.in_p = True
            self.current_data = []
        elif tag == "title":
            self.in_title = True
            self.current_data = []

    def handle_endtag(self, tag):
        if tag in self.ignore_tags:
            self.ignore_depth = max(0, self.ignore_depth - 1)
        if tag == "p":
            self.in_p = False
            p_text = "".join(self.current_data).strip()
            if p_text:
                self.text_content.append(p_text)
        elif tag == "title":
            self.in_title = False
            self.title_text = "".join(self.current_data).strip()

    def handle_data(self, data):
        if self.in_title:
            self.current_data.append(data)
        elif self.in_p:
            self.current_data.append(data)
        elif self.ignore_depth == 0:
            cleaned_data = data.strip()
            if cleaned_data:
                self.all_text.append(cleaned_data)

    def get_parsed_content(self) -> str:
        if self.text_content:
            return "\n\n".join(self.text_content)
        return " ".join(self.all_text)


class WebScraperAgent(BaseAgent):
    """WebScraperAgent fetches and scrapes external pages, including SSRF controls and YouTube fallback routing.
    Hardened with round-robin User-Agent rotation, alternate URL failovers, backoff with jitter,
    and automatic RSS full-text scraping.
    """

    USER_AGENTS = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Safari/605.1.15",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Mobile/15E148 Safari/604.1",
        "Mozilla/5.0 (iPad; CPU OS 17_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Mobile/15E148 Safari/604.1",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 Edg/120.0.0.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 Edg/120.0.0.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
        "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:109.0) Gecko/20100101 Firefox/119.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36",
    ]

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        proxy_agent: Optional[str] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["data.scrape"], bus, token_authority, wiki_index)
        self.proxy_agent = proxy_agent
        self.timeout = 10.0
        self.max_retries = 2
        self._blocked_domains: List[str] = self._load_blocklist()
        self._ua_index = 0

    @staticmethod
    def _load_blocklist() -> List[str]:
        import os
        from pathlib import Path
        project_root = Path(__file__).resolve().parents[3]
        blocklist_path = project_root / "config" / "blocked_domains.txt"
        if not blocklist_path.exists():
            return []
        domains: List[str] = []
        with open(blocklist_path, "r", encoding="utf-8") as f:
            for line in f:
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    domains.append(stripped.lower())
        return domains

    def _is_blocked(self, hostname: str) -> bool:
        hostname = hostname.lower()
        for blocked in self._blocked_domains:
            if hostname == blocked or hostname.endswith("." + blocked):
                return True
        return False

    def apply_retry_params(self, params: Dict[str, Any]) -> None:
        super().apply_retry_params(params)
        self.timeout = float(params.get("timeout", self.timeout))
        self.max_retries = int(params.get("max_retries", self.max_retries))

    async def _get_identity_from_proxy(self) -> Tuple[str, Optional[str]]:
        if not self.proxy_agent:
            # Rotate User-Agent using a round-robin index
            ua = self.USER_AGENTS[self._ua_index % len(self.USER_AGENTS)]
            self._ua_index += 1
            return ua, None

        temp_id = f"temp-scraper-ua-{uuid.uuid4()}"
        await self.bus.register(temp_id, [])
        temp_queue = await self.bus.get_queue(temp_id)

        scoped_token = self.token_authority.create_token(
            session_id=temp_id,
            capabilities=["proxy.get_identity"],
            lifespan=60,
        )

        req_msg = {
            "sender": temp_id,
            "receiver": self.proxy_agent,
            "correlation_id": str(uuid.uuid4()),
            "token": scoped_token,
            "type": "proxy.get_identity",
            "payload": {},
        }

        try:
            await self.bus.send_message(self.proxy_agent, req_msg)
            resp = await asyncio.wait_for(temp_queue.get(), timeout=3.0)
            temp_queue.task_done()

            payload = resp.payload if hasattr(resp, "payload") else resp.get("payload")
            user_agent = payload.get("user_agent", "Mozilla/5.0")
            proxy_url = payload.get("proxy")
            return user_agent, proxy_url
        except Exception:
            # Fall back to round-robin rotation
            ua = self.USER_AGENTS[self._ua_index % len(self.USER_AGENTS)]
            self._ua_index += 1
            return ua, None
        finally:
            await self.bus.unregister(temp_id)

    async def _transcribe_audio_fallback(self, audio_file: str) -> Optional[str]:
        voice_agents = await self.bus.discover("data.voice")
        if not voice_agents:
            return None

        target_voice = voice_agents[0]
        temp_id = f"temp-scraper-voice-{uuid.uuid4()}"
        await self.bus.register(temp_id, [])
        temp_queue = await self.bus.get_queue(temp_id)

        scoped_token = self.token_authority.create_token(
            session_id=temp_id,
            capabilities=["data.voice"],
            lifespan=60,
        )

        req_msg = {
            "sender": temp_id,
            "receiver": target_voice,
            "correlation_id": str(uuid.uuid4()),
            "token": scoped_token,
            "type": "data.voice",
            "payload": {"action": "stt", "audio_path": audio_file},
        }

        try:
            await self.bus.send_message(target_voice, req_msg)
            resp = await asyncio.wait_for(temp_queue.get(), timeout=30.0)
            temp_queue.task_done()

            payload = resp.payload if hasattr(resp, "payload") else resp.get("payload")
            if payload.get("status") == "success":
                return payload.get("text")
            return None
        except Exception:
            return None
        finally:
            await self.bus.unregister(temp_id)

    def _execute_http_get(self, url: str, user_agent: str) -> Tuple[int, str, dict]:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": user_agent},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as response:
            code = response.getcode()
            body = response.read().decode("utf-8", errors="ignore")
            headers = dict(response.info())
            return code, body, headers

    async def _publish_filter_unavailable(self) -> None:
        import time
        try:
            self_token = self.token_authority.create_token(
                session_id=self.agent_id,
                capabilities=["orchestrator.audit"],
                lifespan=60
            )
            await self.bus.send_message("agent-kernel-auditor", {
                "sender": self.agent_id,
                "receiver": "agent-kernel-auditor",
                "correlation_id": str(uuid.uuid4()),
                "token": self_token,
                "type": "audit.record",
                "payload": {
                    "event": "security.filter_unavailable",
                    "source_agent": self.agent_id,
                    "timestamp": time.time()
                }
            })
        except Exception as audit_err:
            logger.warning(f"Could not publish security.filter_unavailable to auditor: {audit_err}")

    async def _filter_and_respond(
        self,
        message: Union[Message, Dict[str, Any]],
        raw_text: str,
        url: str,
        correlation_id: str,
        extra_payload_fields: Optional[Dict[str, Any]] = None,
    ) -> None:
        if extra_payload_fields is None:
            extra_payload_fields = {}

        filter_agents = await self.bus.discover("security.content_filter", exclude_agent_id=self.agent_id)
        if not filter_agents:
            logger.warning(
                f"[{correlation_id}] ContentSecurityFilter not available – scraped content is UNSANITISED. Returning raw content."
            )
            await self._publish_filter_unavailable()
            response_payload = {
                "status": "success",
                "text": raw_text,
                **extra_payload_fields
            }
            await self.send_response(message, response_payload)
            return

        temp_id = f"temp-scraper-filter-{uuid.uuid4()}"
        await self.bus.register(temp_id, [])
        temp_queue = await self.bus.get_queue(temp_id)

        try:
            scoped_token = self.token_authority.create_token(
                session_id=temp_id,
                capabilities=["security.content_filter"],
                lifespan=60,
            )

            req_msg = {
                "sender": temp_id,
                "receiver": filter_agents[0],
                "correlation_id": str(uuid.uuid4()),
                "token": scoped_token,
                "type": "security.content_filter",
                "payload": {"content": raw_text, "source_url": url},
            }

            await self.bus.send_message(filter_agents[0], req_msg)
            resp = await asyncio.wait_for(temp_queue.get(), timeout=10.0)
            temp_queue.task_done()

            payload = resp.payload if hasattr(resp, "payload") else resp.get("payload")
            if isinstance(payload, dict):
                filtered_text = payload.get("content", raw_text)
            else:
                filtered_text = str(payload)

            response_payload = {
                "status": "success",
                "text": filtered_text,
                "content": payload.get("content") if isinstance(payload, dict) else filtered_text,
                "trust_level": payload.get("trust_level") if isinstance(payload, dict) else None,
                "filtered": payload.get("filtered") if isinstance(payload, dict) else False,
                "stripped_patterns": payload.get("stripped_patterns") if isinstance(payload, dict) else [],
                **extra_payload_fields
            }
            await self.send_response(message, response_payload)
        except Exception as e:
            logger.error(f"Error calling ContentSecurityFilter: {e}. Falling back to raw content.")
            await self._publish_filter_unavailable()
            response_payload = {
                "status": "success",
                "text": raw_text,
                **extra_payload_fields
            }
            await self.send_response(message, response_payload)
        finally:
            await self.bus.unregister(temp_id)

    def _parse_rss_feed(self, xml_content: str) -> List[str]:
        """Parses RSS XML using xml.etree.ElementTree to extract article links."""
        links = []
        try:
            root = ET.fromstring(xml_content.strip())
            # 1. RSS 2.0 parser loop
            for item in root.iter("item"):
                link_elem = item.find("link")
                if link_elem is not None and link_elem.text:
                    links.append(link_elem.text.strip())
            
            # 2. Atom fallback parser loop
            if not links:
                for elem in root.iter():
                    if elem.tag.endswith("link"):
                        href = elem.get("href")
                        if href:
                            links.append(href.strip())
                    elif elem.tag.endswith("entry"):
                        link_elem = elem.find("link")
                        if link_elem is not None:
                            href = link_elem.get("href")
                            if href:
                                links.append(href.strip())
        except Exception as e:
            logger.warning(f"Scraper: failed to parse XML feed: {e}")
        return links

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        url = payload.get("url")
        action = payload.get("action", "fetch")

        if not url:
            await self.send_response(message, {"status": "error", "error": "Missing 'url' in payload"})
            return

        # Domain blocklist check
        try:
            parsed_for_block = urllib.parse.urlparse(url if "://" in url else f"http://{url}")
            check_hostname = parsed_for_block.hostname or ""
            if check_hostname and self._is_blocked(check_hostname):
                await self.send_response(
                    message,
                    {"status": "error", "error": "Domain is blocked."},
                )
                return
        except Exception:
            pass

        # YouTube scenario
        if action == "youtube" or "youtube.com" in url or "youtu.be" in url:
            logger.info(f"Scraper intercepting YouTube URL: '{url}'")

            captions = None
            try:
                from youtube_transcript_api import YouTubeTranscriptApi
                parsed_url = urllib.parse.urlparse(url)
                if "v" in urllib.parse.parse_qs(parsed_url.query):
                    video_id = urllib.parse.parse_qs(parsed_url.query)["v"][0]
                else:
                    video_id = parsed_url.path.strip("/")

                transcript = YouTubeTranscriptApi.get_transcript(video_id)
                captions = " ".join([t["text"] for t in transcript])
            except Exception:
                pass

            if captions:
                corr_id = message.get("correlation_id") if isinstance(message, dict) else message.correlation_id
                await self._filter_and_respond(message, captions, url, corr_id)
                return

            logger.info("No YouTube captions found. Retrying with Voice STT fallback...")
            simulated_audio_file = "downloads/simulated_yt_audio.mp3"
            transcription = await self._transcribe_audio_fallback(simulated_audio_file)
            if transcription:
                corr_id = message.get("correlation_id") if isinstance(message, dict) else message.correlation_id
                await self._filter_and_respond(message, transcription, url, corr_id)
                return

            await self.send_response(
                message,
                {"status": "error", "error": "Media not processable: no captions and STT voice service unavailable."},
            )
            return

        # Standard URL fetch
        try:
            parsed_url = urllib.parse.urlparse(url)
            hostname = parsed_url.hostname
            if not hostname:
                raise ValueError("Could not parse hostname from URL.")

            addr_info = socket.getaddrinfo(hostname, None)
            ip_str = addr_info[0][4][0]
            ip_obj = ipaddress.ip_address(ip_str)

            if ip_obj.is_private or ip_obj.is_loopback:
                await self.send_response(
                    message,
                    {"status": "error", "error": f"SSRF block: destination IP '{ip_str}' is on a private loopback range."},
                )
                return
        except Exception as e:
            await self.send_response(
                message,
                {"status": "error", "error": f"SSRF validation error: {e}"},
            )
            return

        user_agent, _ = await self._get_identity_from_proxy()

        # Alternate URLs / Fallbacks support
        fallbacks = payload.get("fallbacks", [])
        urls_to_try = [url] + list(fallbacks)

        last_exception = None
        for current_url in urls_to_try:
            for attempt in range(self.max_retries + 1):
                try:
                    logger.info(
                        f"Scraper sending HTTP GET to '{current_url}' (attempt {attempt+1}/{self.max_retries+1})..."
                    )
                    code, body, headers = await asyncio.to_thread(self._execute_http_get, current_url, user_agent)

                    # Check if body is an RSS XML feed
                    is_rss = False
                    body_stripped = body.strip()
                    if body_stripped.startswith("<?xml") or "<rss" in body or "<channel>" in body or "<feed" in body:
                        is_rss = True

                    if is_rss:
                        article_urls = self._parse_rss_feed(body)
                        if article_urls:
                            logger.info(f"Detected RSS feed. Fetching full-text for top 3 articles...")
                            scraped_articles = []
                            fetched_count = 0
                            
                            for art_url in article_urls[:3]:
                                try:
                                    logger.info(f"Scraping full-text RSS article: {art_url}")
                                    await asyncio.sleep(0.1)
                                    _, art_body, _ = await asyncio.to_thread(self._execute_http_get, art_url, user_agent)
                                    
                                    # Parse readable text
                                    parser = ArticleTextParser()
                                    parser.feed(art_body)
                                    art_title = parser.title_text or art_url
                                    art_text = parser.get_parsed_content()
                                    
                                    scraped_articles.append(
                                        f"--- Article {fetched_count + 1} ---\n"
                                        f"Title: {art_title}\n"
                                        f"URL: {art_url}\n\n"
                                        f"{art_text}"
                                    )
                                    fetched_count += 1
                                except Exception as art_err:
                                    logger.warning(f"Failed to scrape RSS article {art_url}: {art_err}")
                            
                            # Only raise error if ALL attempts failed
                            if fetched_count == 0 and len(article_urls[:3]) > 0:
                                raise RuntimeError("All top RSS articles failed to fetch.")
                            
                            if scraped_articles:
                                body = "\n\n".join(scraped_articles)

                    corr_id = message.get("correlation_id") if isinstance(message, dict) else message.correlation_id
                    await self._filter_and_respond(
                        message,
                        body[:500000],
                        current_url,
                        corr_id,
                        extra_payload_fields={"status_code": code, "headers": headers}
                    )
                    return
                except Exception as e:
                    last_exception = e
                    # Exponential backoff with random jitter
                    backoff = 2 ** attempt
                    sleep_time = backoff + random.uniform(0, 0.5)
                    logger.warning(f"Attempt {attempt+1} failed for {current_url}: {e}. Retrying in {sleep_time:.2f}s...")
                    await asyncio.sleep(sleep_time)

        await self.send_response(
            message,
            {"status": "error", "error": f"Failed to fetch URL after retries. Exception: {last_exception}"},
        )