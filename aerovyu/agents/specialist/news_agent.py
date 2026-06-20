import os
import re
import time
import uuid
import hashlib
import logging
import asyncio
import json
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.specialist")

NEWS_SOURCES = {
    "reuters": {"url": "https://www.reutersagency.com/feed/", "credibility": 1.0, "topic": "general", "region": "worldwide"},
    "bbc": {"url": "https://feeds.bbci.co.uk/news/rss.xml", "credibility": 1.0, "topic": "general", "region": "worldwide"},
    "thehindu": {"url": "https://www.thehindu.com/feeder/default.rss", "credibility": 0.95, "topic": "general", "region": "india"},
    "techcrunch": {"url": "https://techcrunch.com/feed/", "credibility": 0.90, "topic": "tech", "region": "worldwide"},
    "mit_tech_review": {"url": "https://www.technologyreview.com/feed/", "credibility": 0.95, "topic": "tech", "region": "worldwide"},
    "deccan_chronicle": {"url": "https://www.deccanchronicle.com/rss_feed/", "credibility": 0.75, "topic": "general", "region": "andhrapradesh"},
    "low_cred_blog": {"url": "http://unverifiedblog.com/feed", "credibility": 0.40, "topic": "ai", "region": "worldwide"},
    "times_of_india": {"url": "https://timesofindia.indiatimes.com/rssfeedstopstories.cms", "credibility": 0.85, "topic": "general", "region": "india"},
    "ndtv": {"url": "https://feeds.feedburner.com/ndtvnews-latest", "credibility": 0.85, "topic": "general", "region": "india"},
    "eenadu": {"url": "https://www.eenadu.net/rss/feed.xml", "credibility": 0.80, "topic": "general", "region": "andhrapradesh"}, # Placeholder RSS for Telugu news
    "sakshi": {"url": "https://www.sakshi.com/rss.xml", "credibility": 0.80, "topic": "general", "region": "andhrapradesh"}, # Placeholder RSS for Telugu news
}

CITY_TO_REGION = {
    "vijayawada": "andhrapradesh",
    "amaravati": "andhrapradesh",
    "visakhapatnam": "andhrapradesh",
    "tirupati": "andhrapradesh",
    "hyderabad": "telangana",
    "warangal": "telangana",
    "mumbai": "maharashtra",
    "pune": "maharashtra",
    "delhi": "delhi",
    "new delhi": "delhi",
    "bangalore": "karnataka",
    "bengaluru": "karnataka",
    "chennai": "tamilnadu",
    "kolkata": "westbengal",
    "ahmedabad": "gujarat",
}

def _clean_raw_text(text: str) -> str:
    """Cleans raw RSS article text by removing XML metadata, URLs, dates, boilerplates, and short lines."""
    cleaned_lines = []
    for line in text.splitlines():
        line_stripped = line.strip()
        if not line_stripped:
            continue

        # Skip HTML tags: <img...>, <link...>, <meta...> or XML tags
        if re.match(r"^<[^>]+>$", line_stripped):
            continue
        if "<" in line_stripped and ">" in line_stripped:
            if re.match(r"^<(img|link|meta)\b[^>]*?>$", line_stripped, re.IGNORECASE):
                continue
            line_no_tags = re.sub(r"<[^>]+>", "", line_stripped).strip()
            if not line_no_tags:
                continue
            line_stripped = line_no_tags

        # Skip URLs and lines starting with http
        if line_stripped.startswith("https://") or line_stripped.startswith("http://"):
            continue
        if re.match(r"^https?://[^\s]+$", line_stripped) or re.match(r"^[^\s]+\.(com|org|net|xml|png|jpg)/?.*$", line_stripped):
            continue

        # Skip lines that are entirely numeric, ISO dates, or timestamps
        if re.match(r"^[\d\-\:\s\+\/\.\,a-zA-Z]+$", line_stripped):
            if re.match(r"^[\d\-\:\s\+\/\.\,]+(gmt|am|pm)?$", line_stripped, re.IGNORECASE):
                continue

        # Remove lines containing specific boilerplate keywords
        bad_words = ["rss for node", "hourly", "en-us", "wordpress.org", "xmlns", "xml version"]
        if any(w in line_stripped.lower() for w in bad_words):
            continue

        # Skip lines shorter than 40 characters
        if len(line_stripped) < 40:
            continue

        cleaned_lines.append(line_stripped)

    cleaned_text = "\n".join(cleaned_lines).strip()
    if len(cleaned_text) < 50:
        return "[Article content requires Ollama for proper summarization]"
    return cleaned_text

# Maps URL → (topic, region) for fast lookup at summarize time
_URL_TO_META: Dict[str, Dict[str, str]] = {
    info["url"]: {"topic": info["topic"], "region": info["region"], "name": name}
    for name, info in NEWS_SOURCES.items()
}



def _meta_from_url(url: str) -> Dict[str, str]:
    """Returns topic/region/name for a URL, with fuzzy base-domain fallback."""
    if url in _URL_TO_META:
        return _URL_TO_META[url]
    # Fuzzy: match by base domain (handles trailing slashes, query params, redirects)
    try:
        import urllib.parse
        parsed = urllib.parse.urlparse(url)
        base_domain = parsed.netloc.lower()
        for known_url, meta in _URL_TO_META.items():
            known_parsed = urllib.parse.urlparse(known_url)
            if known_parsed.netloc.lower() == base_domain:
                return meta
    except Exception:
        pass
    return {"topic": "general", "region": "worldwide", "name": "unknown"}


class NewsAgent(BaseAgent):
    """NewsAgent fetches news feeds, cleanses articles, evaluates source credibility, and summarizes digests."""

    def __init__(self, agent_id: str, bus: Any, token_authority: Any, data_vault: Any, ollama_worker: Optional[Any] = None, wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None):
        super().__init__(agent_id, ["specialist.news"], bus, token_authority, wiki_index)
        self.data_vault = data_vault
        self.ollama_worker = ollama_worker
        from pathlib import Path
        self._load_city_to_region()
        try:
            self.bus.subscribe("config.updated", self._on_config_updated_bus)
        except Exception:
            pass

    def _on_config_updated_bus(self, payload: Any) -> None:
        self._load_city_to_region()

    def _load_city_to_region(self):
        """Loads city to region mapping from config JSON file with module fallback.
        On file corruption, logs a critical warning, notifies admin via telegram.notify,
        and falls back cleanly to the default CITY_TO_REGION dictionary.
        """
        default_map = {
            "vijayawada": "andhrapradesh",
            "amaravati": "andhrapradesh",
            "visakhapatnam": "andhrapradesh",
            "tirupati": "andhrapradesh",
            "hyderabad": "telangana",
            "warangal": "telangana",
            "mumbai": "maharashtra",
            "pune": "maharashtra",
            "delhi": "delhi",
            "new delhi": "delhi",
            "bangalore": "karnataka",
            "bengaluru": "karnataka",
            "chennai": "tamilnadu",
            "kolkata": "westbengal",
            "ahmedabad": "gujarat",
        }
        self.city_to_region = dict(default_map)
        os.makedirs("config", exist_ok=True)
        from pathlib import Path
        path = Path("config/city_region_map.json")
        if not path.exists():
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(self.city_to_region, f, indent=2)
            except Exception as e:
                logger.error(f"Failed to write default city region map to JSON: {e}")
        else:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = f.read()
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    self.city_to_region = {}
                    for k, v in loaded.items():
                        val = str(v).strip().lower().replace(" ", "").replace("_", "")
                        if val in ("andhra", "andhra_pradesh"):
                            val = "andhrapradesh"
                        self.city_to_region[str(k).strip().lower()] = val
                else:
                    raise ValueError("city_region_map.json is not a dict")
            except Exception as e:
                logger.critical(f"city_region_map.json is corrupt or unreadable: {e}. Falling back to defaults.")
                self.city_to_region = dict(default_map)
                # Notify admin asynchronously if bus is available
                try:
                    asyncio.ensure_future(self._notify_telegram_admin(
                        f"⚠️ city_region_map.json is corrupt: {e}. Using default city mappings."
                    ))
                except Exception:
                    pass

    async def _notify_telegram_admin(self, text: str) -> None:
        """Helper to send a plain notification to the Telegram admin channel."""
        try:
            receivers = await self.bus.discover("interface.telegram")
            for receiver in receivers:
                token = self.token_authority.create_token(
                    session_id=self.agent_id,
                    capabilities=["interface.telegram"],
                    lifespan=60,
                    agent_id=self.agent_id
                )
                await self.bus.send_message(receiver, {
                    "sender": self.agent_id,
                    "receiver": receiver,
                    "correlation_id": f"news-notify-{uuid.uuid4()}",
                    "token": token,
                    "type": "telegram.notify",
                    "payload": {"text": text}
                })
        except Exception as exc:
            logger.warning(f"NewsAgent: Failed to send telegram admin notification: {exc}")

    async def _call_agent(self, receiver: str, type_str: str, payload: Dict[str, Any], capability: str, timeout: float = 10.0) -> Dict[str, Any]:
        temp_id = f"temp-{self.agent_id}-{uuid.uuid4()}"
        await self.bus.register(temp_id, [])
        token = self.token_authority.create_token(self.agent_id, [capability], lifespan=60)

        msg = {
            "sender": temp_id,
            "receiver": receiver,
            "correlation_id": str(uuid.uuid4()),
            "token": token,
            "type": type_str,
            "payload": payload
        }
        try:
            await self.bus.send_message(receiver, msg)
            queue = await self.bus.get_queue(temp_id)
            response = await asyncio.wait_for(queue.get(), timeout=timeout)
            resp_payload = response.get("payload") if isinstance(response, dict) else getattr(response, "payload", {})
            return resp_payload
        except Exception as e:
            logger.error(f"Error calling agent {receiver}: {e}")
            return {"status": "error", "error": str(e)}
        finally:
            await self.bus.unregister(temp_id)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        msg_type = message.get("type") if isinstance(message, dict) else message.type
        action = payload.get("action") if payload else None

        if msg_type == "config.updated" or action == "reload_config":
            self._load_city_to_region()
            if action == "reload_config":
                await self.send_response(message, {"status": "success", "message": "City mappings reloaded."})
            return

        if not payload:
            await self.send_response(message, {"status": "error", "error": "Missing payload."})
            return

        if action == "fetch":
            await self._handle_fetch(message, payload)
        elif action == "summarize":
            await self._handle_summarize(message, payload)
        else:
            await self.send_response(message, {"status": "error", "error": f"Unknown action: {action}"})

    async def _handle_fetch(self, message: Any, payload: Dict[str, Any]) -> None:
        """Fetches news feeds and stores articles in the database.

        Topic and region from the feed's NEWS_SOURCES entry are stored in the
        upload_session_id field as JSON so they can be recovered at summarize
        time without requiring database schema changes.
        """
        topic = payload.get("topic")
        region = payload.get("region")
        if region:
            region = str(region).strip().lower().replace(" ", "").replace("_", "")

        articles = []
        for name, info in NEWS_SOURCES.items():
            # Apply topic/region pre-filter (skip non-matching feeds)
            source_topic = info["topic"]
            source_region = info["region"]
            if topic:
                # "ai" topic maps to "tech" sources as well
                if source_topic != topic and not (topic == "ai" and source_topic == "tech"):
                    continue
            if region and source_region != region:
                continue

            # Scrape content
            scrape_res = await self._call_agent("agent-scraper", "data.scrape", {"url": info["url"], "action": "fetch"}, "data.scrape")
            if scrape_res.get("status") == "success" or "text" in scrape_res:
                raw_text = scrape_res.get("text", "<html><body>Mock news article about AI.</body></html>")

                # Cleanse content
                clean_res = await self._call_agent("agent-cleanser", "data.cleanse", {"raw_html": raw_text}, "data.cleanse")
                clean_text = clean_res.get("cleaned_text", "Cleaned news text.")

                # Encrypt and store in vault
                corr_id = f"news-{name}-{int(time.time())}"
                plaintext_sha256 = hashlib.sha256(clean_text.encode('utf-8')).hexdigest()
                enc_data = self.data_vault.encrypt(clean_text)
                enc_data_str = json.dumps(enc_data)
                ciphertext_sha256 = hashlib.sha256(enc_data_str.encode('utf-8')).hexdigest()

                os.makedirs("data_lake", exist_ok=True)
                vault_path = os.path.join("data_lake", f"{corr_id}.enc")
                with open(vault_path, "w", encoding="utf-8") as f:
                    f.write(enc_data_str)

                # Encode topic and region into upload_session_id as JSON metadata
                # This avoids needing a DB schema change while preserving the data
                meta_json = json.dumps({"topic": source_topic, "region": source_region, "source_name": name})

                store_payload = {
                    "action": "store",
                    "correlation_id": corr_id,
                    "url": info["url"],
                    "vault_path": vault_path,
                    "plaintext_sha256": plaintext_sha256,
                    "ciphertext_sha256": ciphertext_sha256,
                    "source": "news_agent",
                    "upload_session_id": meta_json,
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "topic": source_topic,
                    "region": source_region
                }
                await self._call_agent("agent-database", "storage.database", store_payload, "storage.database")
                await asyncio.sleep(0.2)

                article_meta = {
                    "title": f"News from {name.capitalize()} ({source_topic}/{source_region})",
                    "url": info["url"],
                    "topic": source_topic,
                    "region": source_region,
                    "timestamp": store_payload["timestamp"],
                    "correlation_id": corr_id
                }
                if info["credibility"] < 0.8:
                    article_meta["credibility_warning"] = True

                articles.append(article_meta)

        if not articles:
            await self.send_response(message, {
                "status": "error",
                "error": "All news feeds failed to respond."
            })
            return

        await self.send_response(message, {
            "status": "success",
            "articles": articles,
            "feedback": {
                "confidence": 0.9,
                "notes": f"Scraped and registered {len(articles)} articles.",
                "warnings": []
            }
        })

    async def _handle_summarize(self, message: Any, payload: Dict[str, Any]) -> None:
        """Summarizes news articles from the database.

        Filtering by topic/region is performed by:
        1. Decoding the upload_session_id field (JSON with topic/region for new records).
        2. Falling back to URL-to-source fuzzy domain matching for legacy records.

        URL exact-string matching has been removed because real-world feed URLs
        may have redirects, trailing slashes, or query parameters.
        """
        topic = payload.get("topic")
        region = payload.get("region")
        language = payload.get("language", "en")

        city = payload.get("city") or payload.get("location")
        warning_note = ""
        if city:
            city_clean = str(city).strip()
            city_lower = city_clean.lower()
            if city_lower in self.city_to_region:
                region = self.city_to_region[city_lower]
            else:
                region = "india"
                warning_note = f"I don't have specific news feeds for {city_clean}, but here is general India news.\n\n"

        # Query DatabaseAgent for all news_agent records
        query_res = await self._call_agent(
            "agent-database",
            "storage.database",
            {"action": "query", "field": "source", "value": "news_agent"},
            "storage.database"
        )
        records = query_res.get("records", [])

        if not records:
            await self.send_response(message, {
                "status": "success",
                "digest": "No articles found. Feeds may still be loading. Try again in 15 s.",
                "article_count": 0,
                "actual_outcome": {"type": "news_digest"}
            })
            return

        def filter_records(target_region):
            matched = []
            for r in records:
                record_topic = r.get("topic")
                record_region = r.get("region")
                upload_session_id = r.get("upload_session_id", "")
                source_name = "Unknown Source"
                try:
                    if not record_topic or not record_region:
                        if upload_session_id and upload_session_id.startswith("{"):
                            meta = json.loads(upload_session_id)
                            record_topic = record_topic or meta.get("topic", "general")
                            record_region = record_region or meta.get("region", "worldwide")
                            source_name = meta.get("source_name", "Unknown Source").capitalize()
                        else:
                            url_meta = _meta_from_url(r.get("url", ""))
                            record_topic = record_topic or url_meta.get("topic", "general")
                            record_region = record_region or url_meta.get("region", "worldwide")
                            source_name = url_meta.get("name", "unknown").capitalize()
                    else:
                        if upload_session_id and upload_session_id.startswith("{"):
                            meta = json.loads(upload_session_id)
                            source_name = meta.get("source_name", "Unknown Source").capitalize()
                        else:
                            url_meta = _meta_from_url(r.get("url", ""))
                            source_name = url_meta.get("name", "unknown").capitalize()
                except Exception:
                    url_meta = _meta_from_url(r.get("url", ""))
                    record_topic = record_topic or url_meta.get("topic", "general")
                    record_region = record_region or url_meta.get("region", "worldwide")
                    source_name = url_meta.get("name", "unknown").capitalize()

                # Ensure defaults
                record_topic = record_topic or "general"
                record_region = record_region or "worldwide"

                # Apply region normalization prior to matching
                rec_reg_clean = str(record_region).strip().lower().replace(" ", "").replace("_", "")
                target_reg_clean = str(target_region).strip().lower().replace(" ", "").replace("_", "") if target_region else None

                # Apply topic/region filter only when the caller specified them
                if topic:
                    # "ai" topic matches records stored as "tech" (AI is subset of tech)
                    if record_topic != topic and not (topic == "ai" and record_topic == "tech"):
                        continue
                if target_reg_clean and rec_reg_clean != target_reg_clean:
                    continue

                matched.append((r, record_topic, source_name))
            return matched

        matched_records = filter_records(region)
        if not matched_records and region and region != "india":
            matched_records = filter_records("india")
            warning_note = "No local news feeds available. Showing national news instead.\n\n"

        summaries = []
        for r, record_topic, source_name in matched_records:

            # Decrypt content from vault
            vault_path = r.get("vault_path")
            if vault_path and os.path.exists(vault_path):
                with open(vault_path, "r", encoding="utf-8") as f:
                    enc_text_str = f.read()
                try:
                    enc_data = json.loads(enc_text_str)
                    decrypted_text = self.data_vault.decrypt(enc_data)
                except Exception:
                    decrypted_text = "Failed to decrypt article contents."
            else:
                decrypted_text = "Article content file is missing."

            # Clean the raw decrypted text
            cleaned_text = _clean_raw_text(decrypted_text)

            # Summarize via Ollama, fall back to text excerpt if Ollama offline/unavailable
            prompt = "Summarize the following news article in 3 sentences. Return ONLY the summary."
            # Fallback: first 500 characters of cleaned text
            summary = (cleaned_text[:500].strip() + "...") if len(cleaned_text) > 500 else cleaned_text.strip()
            if self.ollama_worker:
                res = await self.ollama_worker.enqueue(prompt, cleaned_text)
                ollama_content = res.get("content", "").strip()
                # Only use Ollama result if it's not a mock/fallback
                if ollama_content and not res.get("mock"):
                    summary = ollama_content

            # Translate if requested
            if language == "te":
                trans_res = await self._call_agent(
                    "agent-translator", "data.translate",
                    {"text": summary, "target_lang": "te"},
                    "data.translate"
                )
                summary = trans_res.get("translated_text", summary)

            summaries.append((source_name, record_topic, summary))

        # Assemble markdown digest
        digest = ""
        if warning_note:
            digest += warning_note
        digest += "# 📰 News Summary Digest\n\n"
        if not summaries:
            digest += "No articles found. Feeds may still be loading. Try again in 15 s.\n"
        else:
            for idx, (src_name, rec_topic, summ) in enumerate(summaries):
                digest += f"## {idx + 1}. {src_name} [{rec_topic.upper()}]\n{summ}\n\n"

        await self.send_response(message, {
            "status": "success",
            "digest": digest,
            "article_count": len(summaries),
            "actual_outcome": {"type": "news_digest"},
            "feedback": {
                "confidence": 0.85,
                "notes": f"Assembled summaries for {len(summaries)} news articles.",
                "warnings": []
            }
        })

    async def run(self) -> None:
        """Starts the news agent execution loop along with the background feed checker."""
        self._checker_task = asyncio.create_task(self._feed_health_loop(), name="feed-health-checker")
        try:
            await super().run()
        finally:
            if hasattr(self, "_checker_task") and self._checker_task:
                self._checker_task.cancel()
                try:
                    await self._checker_task
                except asyncio.CancelledError:
                    pass

    async def _feed_health_loop(self) -> None:
        """Background loop to check news feed health using configurable interval.
        Uses AEROVYU_FEED_CHECK_HOURS env var (default 24 hours).
        HEAD request falls back to GET for 405/403 responses.
        Sends telegram.notify when a feed reaches 3 consecutive failures.
        """
        import urllib.request
        import urllib.error

        failure_counts = {}
        # Read check interval from env (default 24h)
        try:
            check_hours = float(os.environ.get("AEROVYU_FEED_CHECK_HOURS", "24"))
        except (ValueError, TypeError):
            check_hours = 24.0
        check_interval = check_hours * 3600.0

        # Wait a short moment after system startup
        await asyncio.sleep(5)
        while self._running:
            try:
                for name, info in NEWS_SOURCES.items():
                    url = info["url"]
                    region = info["region"]
                    success = False
                    try:
                        # Try HEAD first
                        req = urllib.request.Request(url, method="HEAD")
                        req.add_header("User-Agent", "AeroVyu-HealthChecker/1.0")
                        try:
                            with urllib.request.urlopen(req, timeout=4.0) as response:
                                if 200 <= response.status < 400:
                                    success = True
                                else:
                                    logger.warning(f"Feed check HEAD status {response.status} for {url}")
                        except urllib.error.HTTPError as http_err:
                            # Fall back to GET on 405 Method Not Allowed or 403 Forbidden
                            if http_err.code in (405, 403):
                                logger.info(f"Feed HEAD returned {http_err.code} for {url}, falling back to GET")
                                req_get = urllib.request.Request(url, method="GET")
                                req_get.add_header("User-Agent", "AeroVyu-HealthChecker/1.0")
                                with urllib.request.urlopen(req_get, timeout=6.0) as resp_get:
                                    if 200 <= resp_get.status < 400:
                                        success = True
                                    else:
                                        logger.warning(f"Feed GET also failed {resp_get.status} for {url}")
                            else:
                                raise
                    except Exception as e:
                        logger.warning(f"Feed check failed for {url}: {e}")

                    if success:
                        failure_counts[url] = 0
                    else:
                        failure_counts[url] = failure_counts.get(url, 0) + 1
                        if failure_counts[url] >= 3:
                            logger.error(f"Feed broken (3+ consecutive failures): {url}")
                            # Send telegram.notify alert for broken feeds
                            await self._notify_telegram_admin(
                                f"🚨 RSS feed broken: {url} (source: {name}, {failure_counts[url]} consecutive failures)"
                            )
                            # Also alert UI
                            ui_agents = await self.bus.discover("ui.web")
                            for receiver in ui_agents:
                                try:
                                    token = self.token_authority.create_token(
                                        session_id=self.agent_id,
                                        capabilities=["ui.web"],
                                        lifespan=3600,
                                        agent_id=self.agent_id
                                    )
                                    await self.bus.send_message(receiver, {
                                        "sender": self.agent_id,
                                        "receiver": receiver,
                                        "correlation_id": f"feed-broken-{uuid.uuid4()}",
                                        "token": token,
                                        "type": "alert.feed_broken",
                                        "payload": {
                                            "url": url,
                                            "region": region,
                                            "source": name,
                                            "consecutive_failures": failure_counts[url]
                                        }
                                    })
                                except Exception as exc:
                                    logger.error(f"Failed to send alert.feed_broken to UI {receiver}: {exc}")

                # Sleep for the configured interval
                await asyncio.sleep(check_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in feed health check loop: {e}")
                await asyncio.sleep(60)

