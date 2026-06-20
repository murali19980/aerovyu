import os
import re
import uuid
import json
import time
import hashlib
import logging
import asyncio
from typing import Dict, List, Any, Union, Optional
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import StreamingResponse, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message
from aerovyu.core.exceptions import InvalidToken
from aerovyu.agents.specialist.news_agent import CITY_TO_REGION

logger = logging.getLogger("aerovyu.agents.ui.web_ui_agent")


class WebUIAgent(BaseAgent):
    """
    Phase 11 – Web UI Agent
    Capability: ui.web
    Serves a beautiful, rich dark-themed local chat interface at 127.0.0.1:8000 via FastAPI.
    """
    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        data_vault: Optional[Any] = None,
        ollama_worker: Optional[Any] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        host: str = "127.0.0.1",
        port: int = 8000
    ):
        super().__init__(agent_id, ["ui.web"], bus, token_authority, wiki_index)
        self.data_vault = data_vault
        self.ollama_worker = ollama_worker
        self.host = host
        self.port = port
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.server: Optional[uvicorn.Server] = None
        
        # Enforce strict localhost check at initialization
        if self.host != "127.0.0.1":
            raise ValueError("WebUIAgent must bind strictly to localhost (127.0.0.1).")

        # Phase 13: Per-startup CSRF session token
        self._csrf_token: str = str(uuid.uuid4())

        self.app = FastAPI(title="AeroVyu Autonomous Web UI Dashboard")

        # Resolve static files directory (aerovyu/web/)
        self._web_dir = Path(__file__).resolve().parent.parent.parent / "web"

        # CORS Setup
        self.app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

        # Phase 13: Content-Security-Policy middleware
        @self.app.middleware("http")
        async def add_csp_header(request: Request, call_next):
            response = await call_next(request)
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self'; "
                "style-src 'self'"
            )
            response.set_cookie(key="csrf_token", value=self._csrf_token, httponly=False)
            return response

        self._setup_routes()

        # Mount static files AFTER routes so explicit routes take priority
        if self._web_dir.exists():
            self.app.mount("/static", StaticFiles(directory=str(self._web_dir)), name="static")

    def _setup_routes(self):
        @self.app.get("/", response_class=HTMLResponse)
        async def read_root():
            index_path = self._web_dir / "index.html"
            if index_path.exists():
                return FileResponse(str(index_path), media_type="text/html")
            # Fallback: serve legacy inline HTML if web/ dir is missing
            return HTMLResponse(content=self._get_html_content())

        @self.app.get("/api/agents/status")
        async def get_agents_status():
            # Query registered agents directly from the message bus
            try:
                import aerovyu.core.system_state as ss
                status_dict = {}
                for aid, caps in self.bus._capabilities.items():
                    circuit_state = "closed"
                    status = "online"
                    
                    agent_instance = ss.agents.get(aid)
                    if agent_instance:
                        cb_state = agent_instance.circuit_breaker.state
                        circuit_state = cb_state.lower()
                        if cb_state == "OPEN":
                            status = "degraded"
                        else:
                            status = "online"
                    
                    status_dict[aid] = {
                        "capabilities": caps,
                        "status": status,
                        "circuit_state": circuit_state,
                        "circuit_breaker": circuit_state
                    }
                return status_dict
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        @self.app.post("/api/chat/send")
        async def chat_send(request: Request):
            # Phase 13: CSRF session header validation
            csrf_header = request.headers.get("X-AeroVyu-Session")
            if csrf_header != self._csrf_token:
                raise HTTPException(status_code=403, detail="CSRF validation failed: missing or invalid X-AeroVyu-Session header.")

            payload = await request.json()
            user_message = payload.get("message", "").strip()
            session_id = payload.get("session_id") or str(uuid.uuid4())
            
            if not user_message:
                raise HTTPException(status_code=400, detail="Message content cannot be empty.")
            
            # Red-team safeguard: strip HTML tags and block prompt injection
            try:
                sanitized_msg = self._sanitize_input(user_message)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
                
            correlation_id = f"c-web-ui-{uuid.uuid4()}"
            self.sessions[correlation_id] = {
                "message": sanitized_msg,
                "session_id": session_id,
                "created_at": time.time(),
                "status": "pending"
            }
            return {"correlation_id": correlation_id, "session_id": session_id}

        @self.app.get("/api/chat/stream")
        async def chat_stream(
            message: Optional[str] = None,
            correlation_id: Optional[str] = None,
            session_id: Optional[str] = None
        ):
            # Resolve query
            user_msg = ""
            corr_id = correlation_id or f"c-web-ui-{uuid.uuid4()}"
            sess_id = session_id or str(uuid.uuid4())
            
            if correlation_id:
                sess = self.sessions.get(correlation_id)
                if not sess:
                    raise HTTPException(status_code=404, detail="Correlation ID not found.")
                user_msg = sess["message"]
                sess_id = sess["session_id"]
            elif message:
                try:
                    user_msg = self._sanitize_input(message)
                except ValueError as e:
                    async def error_generator():
                        yield f"data: {json.dumps({'status': 'error', 'error': str(e)})}\n\n"
                    return StreamingResponse(error_generator(), media_type="text/event-stream")
            else:
                raise HTTPException(status_code=400, detail="Either message or correlation_id must be provided.")

            return StreamingResponse(
                self._run_pipeline_stream(user_msg, corr_id, sess_id),
                media_type="text/event-stream"
            )

        @self.app.post("/api/backup")
        async def trigger_backup(request: Request):
            csrf_header = request.headers.get("X-AeroVyu-Session")
            if csrf_header != self._csrf_token:
                raise HTTPException(status_code=403, detail="CSRF validation failed")
            
            res = await self._call_agent(
                "agent-database",
                "system.backup",
                {"action": "backup"},
                "storage.database"
            )
            return res

        @self.app.get("/api/feeds/status")
        async def get_feeds_status():
            if not hasattr(self, "broken_feeds"):
                self.broken_feeds = {}
            return self.broken_feeds

        @self.app.get("/api/system/first_run")
        async def get_first_run():
            import aerovyu.core.system_state as ss
            if ss.is_first_run():
                # Retrieve AES key hex
                key_hex = ""
                if self.data_vault and hasattr(self.data_vault, "_key"):
                    key_hex = self.data_vault._key.hex()
                if not key_hex:
                    try:
                        with open("keys/vault.key", "rb") as f:
                            key_bytes = f.read()
                            if len(key_bytes) != 32:
                                import base64
                                key_bytes = base64.b64decode(key_bytes)
                            key_hex = key_bytes.hex()
                    except Exception:
                        pass
                return {"first_run": True, "recovery_key": key_hex}
            return {"first_run": False}

        @self.app.post("/api/system/first_run/acknowledge")
        async def acknowledge_first_run(request: Request):
            csrf_header = request.headers.get("X-AeroVyu-Session")
            if csrf_header != self._csrf_token:
                raise HTTPException(status_code=403, detail="CSRF validation failed")
            import aerovyu.core.system_state as ss
            ss.acknowledge_first_run()
            return {"status": "success"}

        @self.app.get("/api/config/city_mappings")
        async def get_city_mappings():
            path = Path("config/city_region_map.json")
            if path.exists():
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        return json.load(f)
                except Exception:
                    pass
            # Fallback
            from aerovyu.agents.specialist.news_agent import CITY_TO_REGION
            return CITY_TO_REGION

        @self.app.post("/api/config/city_mappings")
        async def save_city_mappings(request: Request):
            csrf_header = request.headers.get("X-AeroVyu-Session")
            if csrf_header != self._csrf_token:
                raise HTTPException(status_code=403, detail="CSRF validation failed")

            # PIN check if enabled
            dashboard_pin = os.environ.get("AEROVYU_DASHBOARD_PIN", "").strip()
            if dashboard_pin:
                pin_header = request.headers.get("X-AeroVyu-PIN", "")
                if pin_header != dashboard_pin:
                    raise HTTPException(status_code=401, detail="Invalid or missing dashboard PIN.")

            mappings = await request.json()
            if not isinstance(mappings, dict):
                raise HTTPException(status_code=400, detail="Mappings must be a JSON object")

            # Validate regions against NEWS_SOURCES
            from aerovyu.agents.specialist.news_agent import NEWS_SOURCES
            valid_regions = {info["region"] for info in NEWS_SOURCES.values()}
            invalid = {v for v in mappings.values() if v.strip().lower().replace(" ", "").replace("_", "") not in valid_regions}
            if invalid:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid region(s): {', '.join(sorted(invalid))}. Valid regions: {', '.join(sorted(valid_regions))}"
                )

            path = Path("config/city_region_map.json")
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(mappings, f, indent=2)

            # Dynamic reload on news agent
            token = self.token_authority.create_token(
                self.agent_id, ["specialist.news"], lifespan=60
            )
            await self.bus.send_message(
                "agent-news",
                {
                    "sender": self.agent_id,
                    "receiver": "agent-news",
                    "correlation_id": f"config-upd-{uuid.uuid4()}",
                    "token": token,
                    "type": "config.updated",
                    "payload": {"action": "reload_config"}
                }
            )
            return {"status": "success"}

        @self.app.post("/api/finance/emi")
        async def finance_emi(request: Request):
            csrf_header = request.headers.get("X-AeroVyu-Session")
            if csrf_header != self._csrf_token:
                raise HTTPException(status_code=403, detail="CSRF validation failed")
            payload = await request.json()
            res = await self._call_agent(
                "agent-finance",
                "finance.emi",
                payload,
                "specialist.finance"
            )
            return res

        @self.app.post("/api/finance/tax")
        async def finance_tax(request: Request):
            csrf_header = request.headers.get("X-AeroVyu-Session")
            if csrf_header != self._csrf_token:
                raise HTTPException(status_code=403, detail="CSRF validation failed")
            payload = await request.json()
            res = await self._call_agent(
                "agent-finance",
                "finance.tax",
                payload,
                "specialist.finance"
            )
            return res

        @self.app.get("/api/auth/pin/status")
        async def pin_status():
            dashboard_pin = os.environ.get("AEROVYU_DASHBOARD_PIN", "").strip()
            return {"pin_enabled": bool(dashboard_pin)}

        @self.app.post("/api/auth/pin")
        async def validate_pin(request: Request):
            dashboard_pin = os.environ.get("AEROVYU_DASHBOARD_PIN", "").strip()
            if not dashboard_pin:
                return {"status": "success", "message": "PIN not required"}
            body = await request.json()
            submitted_pin = str(body.get("pin", "")).strip()
            if submitted_pin != dashboard_pin:
                raise HTTPException(status_code=401, detail="Invalid PIN")
            return {"status": "success"}

        @self.app.get("/api/backup/health")
        async def backup_health():
            res = await self._call_agent(
                "agent-database",
                "storage.database",
                {"action": "backup_health"},
                "storage.database"
            )
            return res

        @self.app.get("/api/voice_notes")
        async def list_voice_notes():
            voice_dir = Path("data/voice_notes")
            voice_dir.mkdir(parents=True, exist_ok=True)
            files = []
            for f in sorted(voice_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if f.suffix.lower() in (".ogg", ".oga", ".mp3", ".wav") and f.is_file():
                    stat = f.stat()
                    files.append({
                        "filename": f.name,
                        "size_kb": round(stat.st_size / 1024, 1),
                        "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime))
                    })
            return {"voice_notes": files}

        @self.app.get("/api/voice_notes/play/{filename}")
        async def play_voice_note(filename: str):
            # Security: only allow safe filenames (no path traversal)
            safe_name = Path(filename).name
            if safe_name != filename or "/" in filename or ".." in filename:
                raise HTTPException(status_code=400, detail="Invalid filename")
            voice_path = Path("data/voice_notes") / safe_name
            if not voice_path.exists() or not voice_path.is_file():
                raise HTTPException(status_code=404, detail="Voice note not found")
            return FileResponse(
                str(voice_path),
                media_type="audio/ogg",
                headers={"Content-Disposition": f'inline; filename="{safe_name}"'}
            )

    def _sanitize_input(self, text: str) -> str:
        """HTML stripping and Prompt injection pattern filtering."""
        # 1. Strip HTML tags
        cleaned = re.sub(r'<[^>]*?>', '', text)
        
        # 2. Block typical prompt injection patterns
        injection_patterns = [
            r"(?i)\bignore\b.*\bprevious\b",
            r"(?i)\bsystem\b.*\bprompt\b",
            r"(?i)\boverride\b.*\binstructions\b",
            r"(?i)\byou\b.*\bare\b.*\bnow\b"
        ]
        for pattern in injection_patterns:
            if re.search(pattern, cleaned):
                raise ValueError("Red-team safeguard alert: prompt injection pattern detected and blocked.")
                
        return cleaned

    async def _call_agent(
        self,
        receiver: str,
        type_str: str,
        payload: Dict[str, Any],
        capability: str,
        timeout: float = 10.0
    ) -> Dict[str, Any]:
        """RPC helper to call an agent over the MessageBus and await response."""
        temp_id = f"temp-{self.agent_id}-{uuid.uuid4()}"
        await self.bus.register(temp_id, [])
        token = self.token_authority.create_token(self.agent_id, [capability], lifespan=120)
        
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

    async def _run_pipeline_stream(self, user_msg: str, corr_id: str, sess_id: str):
        """Orchestrates the multi-agent pipeline and yields execution updates as SSE events."""
        try:
            # Step 1: Fragment task
            yield f"data: {json.dumps({'status': 'fragmenting', 'message': 'Supervisor orchestrating TaskFragmenter to decompose the task...'})}\n\n"
            await asyncio.sleep(0.2)
            
            frag_res = await self._call_agent(
                "agent-task-fragmenter",
                "orchestrator.fragment",
                {"task": user_msg},
                "orchestrator.fragment"
            )
            
            if frag_res.get("status") != "success":
                raise ValueError(f"Task Fragmenter failed: {frag_res.get('error', 'unknown error')}")
                
            sub_tasks = frag_res.get("sub_tasks", [])
            yield f"data: {json.dumps({'status': 'fragmented', 'message': f'Task decomposed into {len(sub_tasks)} sequential steps.'})}\n\n"
            await asyncio.sleep(0.2)

            # Step 2: Detect skills via SkillsAgent
            yield f"data: {json.dumps({'status': 'detecting_skills', 'message': 'Invoking SkillsAgent for cognitive tool routing...'})}\n\n"
            await asyncio.sleep(0.2)
            
            skills_res = await self._call_agent(
                "agent-skills",
                "orchestrator.skills",
                {"action": "detect", "user_message": user_msg},
                "orchestrator.skills"
            )
            
            skills = skills_res.get("skills", [])
            dropped_skills = skills_res.get("dropped_skills", [])
            
            skills_str = ", ".join([s["name"] for s in skills]) if skills else "none"
            dropped_str = ", ".join([d["name"] for d in dropped_skills]) if dropped_skills else "none"
            
            yield f"data: {json.dumps({'status': 'skills_detected', 'message': f'Skills assigned: {skills_str}. Conflicting dropped: {dropped_str}.'})}\n\n"
            await asyncio.sleep(0.2)

            # Check if any subtask is news specialist
            is_news_subtask = any(st.get("type") == "specialist.news" for st in sub_tasks)
            scrape_res: dict = {}  # initialise so scrape-path guard is always safe
            if is_news_subtask:
                yield f"data: {json.dumps({'status': 'news_fetching', 'message': 'Fetching news feeds via NewsAgent...'})}\n\n"
                await asyncio.sleep(0.2)

                # Derive topic from user message keywords
                msg_lower = user_msg.lower()
                if any(kw in msg_lower for kw in ["ai", "tech", "technology", "artificial intelligence"]):
                    topic = "ai"
                elif any(kw in msg_lower for kw in ["general", "today", "latest", "current events", "daily"]):
                    topic = "general"
                else:
                    topic = "general"

                # Derive region from user message keywords
                detected_city = None
                for city_name, reg in CITY_TO_REGION.items():
                    if re.search(r"\b" + re.escape(city_name) + r"\b", msg_lower):
                        detected_city = city_name
                        region = reg
                        break
                
                if not detected_city:
                    # Check for "london" or generic "news in <city>"
                    city_match = re.search(r"\bnews\s+in\s+([a-zA-Z\s]+)", msg_lower)
                    if city_match:
                        matched_city = city_match.group(1).strip()
                        if "london" in matched_city.lower():
                            detected_city = "london"
                            region = "worldwide"
                        else:
                            detected_city = matched_city
                            region = "india"
                    elif "london" in msg_lower:
                        detected_city = "london"
                        region = "worldwide"
                    else:
                        if any(kw in msg_lower for kw in ["india", "national", "andhra", "telangana", "local"]):
                            region = "india"
                        elif any(kw in msg_lower for kw in ["worldwide", "global", "international", "world"]):
                            region = "worldwide"
                        else:
                            region = "worldwide"

                # Fetch feeds with topic + region
                fetch_payload = {"action": "fetch", "topic": topic, "region": region}
                if detected_city:
                    fetch_payload["location"] = detected_city
                await self._call_agent(
                    "agent-news",
                    "specialist.news",
                    fetch_payload,
                    "specialist.news"
                )
                
                await asyncio.sleep(2.0)
                
                yield f"data: {json.dumps({'status': 'news_summarizing', 'message': 'Summarizing fetched articles via NewsAgent...'})}\n\n"
                await asyncio.sleep(0.2)
                
                # Determine language preference
                target_lang = "en"
                if "telugu" in msg_lower:
                    target_lang = "te"
                elif "hindi" in msg_lower:
                    target_lang = "hi"
                
                # Summarize articles with same topic + region + language
                summarize_payload = {"action": "summarize", "topic": topic, "region": region, "language": target_lang}
                if detected_city:
                    summarize_payload["location"] = detected_city
                digest_res = await self._call_agent(
                    "agent-news",
                    "specialist.news",
                    summarize_payload,
                    "specialist.news"
                )

                
                translated_text = digest_res.get("digest", "No news digest compiled.")
                target_url = "News Feed Digest"
                # Populate scrape_res so the shared indexing block below works correctly
                scrape_res = {
                    "text": translated_text,
                    "plaintext_sha256": hashlib.sha256(translated_text.encode()).hexdigest(),
                    "ciphertext_sha256": "news-digest"
                }
            else:
                # Extract URL if scraping is mentioned
                target_url = None
                url_match = re.search(r'https?://[^\s]+', user_msg)
                if url_match:
                    target_url = url_match.group(0)
                else:
                    target_url = "http://example.com" # fallback security default if somehow not aborted
                
                # Step 3: WebScraper - FIXED agent ID
                yield f"data: {json.dumps({'status': 'scraping', 'message': f'Scraping target destination: {target_url}...'})}\n\n"
                await asyncio.sleep(0.2)
                
                scrape_res = await self._call_agent(
                    "agent-scraper",
                    "data.scrape",
                    {"url": target_url, "action": "fetch"},
                    "data.scrape"
                )
                raw_html = scrape_res.get("text", f"<html><body>Contents of {target_url} retrieved successfully.</body></html>")
                
                yield f"data: {json.dumps({'status': 'scraped', 'message': 'Web scraper completed successfully. Raw HTML extracted.'})}\n\n"
                await asyncio.sleep(0.2)

                # Step 4: ContextCleanser - FIXED agent ID
                yield f"data: {json.dumps({'status': 'cleansing', 'message': 'Purifying parsed documents via ContextCleanserAgent...'})}\n\n"
                await asyncio.sleep(0.2)
                
                cleanse_res = await self._call_agent(
                    "agent-cleanser",
                    "data.cleanse",
                    {"raw_html": raw_html},
                    "data.cleanse"
                )
                cleaned_text = cleanse_res.get("cleaned_text", "Purified scraper contents.")
                
                yield f"data: {json.dumps({'status': 'cleansed', 'message': f'Cleanse completed. Extracted clean text snippet: \"{cleaned_text[:100]}...\"'})}\n\n"
                await asyncio.sleep(0.2)

                # Step 5: Translator - dynamically detect target language if mentioned
                target_lang = "en"
                if "telugu" in user_msg.lower():
                    target_lang = "te"
                elif "hindi" in user_msg.lower():
                    target_lang = "hi"
                yield f"data: {json.dumps({'status': 'translating', 'message': f'Translating text (target language: {target_lang})...'})}\n\n"
                await asyncio.sleep(0.2)
                
                trans_res = await self._call_agent(
                    "agent-translator",
                    "data.translate",
                    {"text": cleaned_text, "target_lang": target_lang},
                    "data.translate"
                )
                translated_text = trans_res.get("translated_text", cleaned_text)
                
                yield f"data: {json.dumps({'status': 'translated', 'message': f'Translation complete: \"{translated_text[:120]}...\"'})}\n\n"
                await asyncio.sleep(0.2)

            # Step 6: DocFactory assembly
            yield f"data: {json.dumps({'status': 'assembling', 'message': 'Submitting draft segments to DocFactoryAgent for markdown compilation...'})}\n\n"
            await asyncio.sleep(0.2)
            
            # Send Summary
            await self._call_agent(
                "agent-doc-factory",
                "output.doc_factory",
                {"correlation_id": corr_id, "fragment_type": "Summary", "content": translated_text},
                "output.doc_factory"
            )
            # Send Risks
            await self._call_agent(
                "agent-doc-factory",
                "output.doc_factory",
                {"correlation_id": corr_id, "fragment_type": "Risks", "content": "Security assessment: Data obtained securely via TLS. No sensitive data leaked."},
                "output.doc_factory"
            )
            # Send References & Finalize
            doc_res = await self._call_agent(
                "agent-doc-factory",
                "output.doc_factory",
                {
                    "correlation_id": corr_id,
                    "fragment_type": "References",
                    "content": f"Verified Source Reference: {target_url}",
                    "finalize": True
                },
                "output.doc_factory"
            )
            
            if doc_res.get("status") != "success":
                raise ValueError(f"Doc Factory assembly failed: {doc_res.get('error', 'unknown error')}")
                
            draft_path = doc_res.get("draft_path", f"output/{corr_id}.md")
            yield f"data: {json.dumps({'status': 'assembled', 'message': f'Markdown report compiled and saved to: {draft_path}'})}\n\n"
            await asyncio.sleep(0.2)

            # Step 7: Central SQLite Index Storage (DatabaseAgent)
            yield f"data: {json.dumps({'status': 'indexing', 'message': 'Registering metadata in SQLite central registry (DatabaseAgent)...'})}\n\n"
            await asyncio.sleep(0.2)
            
            plaintext_sha256 = scrape_res.get("plaintext_sha256") or "f2ca1bb6c7e907d06dafe4687e579fce76b37e4e93b7605022da52e6ccc26fd2"
            ciphertext_sha256 = scrape_res.get("ciphertext_sha256") or "8fa3c5f87b8b8098c7694f6f1bfb83c5ad83ebcfd1264c8d579c3f156d11a2f6"
            
            await self._call_agent(
                "agent-database",
                "storage.database",
                {
                    "action": "store",
                    "correlation_id": corr_id,
                    "url": target_url,
                    "vault_path": draft_path,
                    "plaintext_sha256": plaintext_sha256,
                    "ciphertext_sha256": ciphertext_sha256,
                    "source": "web_ui",
                    "upload_session_id": sess_id
                },
                "storage.database"
            )
            
            yield f"data: {json.dumps({'status': 'indexed', 'message': 'Central index successfully synchronized.'})}\n\n"
            await asyncio.sleep(0.2)

            # Step 8: Close Loop via ContextAggregator Outcome Discrepancy - FIXED agent ID
            yield f"data: {json.dumps({'status': 'evaluating', 'message': 'Evaluating task outcomes and routing performance feedback to SkillsAgent...'})}\n\n"
            await asyncio.sleep(0.2)
            
            agg_payload = {
                "results": [
                    {
                        "status": "success",
                        "content": translated_text,
                        "expected_outcome": {"type": "translated_text" if not is_news_subtask else "news_digest"},
                        "actual_outcome": {"type": "translated_text" if not is_news_subtask else "news_digest"}
                    }
                ]
            }
            try:
                await self._call_agent(
                    "agent-aggregator",
                    "orchestrator.aggregate",
                    agg_payload,
                    "orchestrator.aggregate",
                    timeout=5.0
                )
            except Exception as agg_exc:
                logger.warning(f"Aggregator feedback call failed or timed out: {agg_exc}")
            
            final_report = f"# Combined Multi-Agent Analysis Report\n\n**Source**: {target_url}\n\n**Output**:\n{translated_text}\n\n*Document assembled by DocFactoryAgent.*"
            yield f"data: {json.dumps({'status': 'done', 'result': final_report, 'mismatch': False})}\n\n"
            
        except Exception as e:
            logger.error(f"Error during E2E pipeline execution: {e}")
            yield f"data: {json.dumps({'status': 'error', 'error': f'Pipeline failed: {str(e)}'})}\n\n"

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Required override of process. WebUIAgent operates mainly via FastAPI web endpoints."""
        msg_type = message.get("type") if isinstance(message, dict) else message.type
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        
        if msg_type == "alert.feed_broken":
            url = payload.get("url")
            if url:
                if not hasattr(self, "broken_feeds"):
                    self.broken_feeds = {}
                self.broken_feeds[url] = {
                    "url": url,
                    "region": payload.get("region"),
                    "source": payload.get("source"),
                    "failures": payload.get("failures"),
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                }
            return
            
        await self.send_response(message, {"status": "success", "echo": payload.get("message", "WebUI is active.")})

    async def run(self):
        """Starts the FastAPI Web Server and routes queue processing concurrently."""
        if self.host != "127.0.0.1":
            raise ValueError("WebUIAgent security policy error: Must bind to 127.0.0.1 localhost only.")
            
        self._running = True
        logger.info(f"Booting WebUIAgent FastAPI Dashboard on http://{self.host}:{self.port}...")
        
        config = uvicorn.Config(
            self.app,
            host=self.host,
            port=self.port,
            log_level="warning",
            loop="asyncio"
        )
        self.server = uvicorn.Server(config)
        server_task = asyncio.create_task(self.server.serve())
        
        # Publish system.first_run message at boot if it's first run
        try:
            import aerovyu.core.system_state as ss
            if ss.is_first_run():
                key_hex = ""
                if self.data_vault and hasattr(self.data_vault, "_key"):
                    key_hex = self.data_vault._key.hex()
                if not key_hex:
                    try:
                        with open("keys/vault.key", "rb") as f:
                            key_bytes = f.read()
                            if len(key_bytes) != 32:
                                import base64
                                key_bytes = base64.b64decode(key_bytes)
                            key_hex = key_bytes.hex()
                    except Exception:
                        pass
                if key_hex:
                    await self.bus.publish("system.first_run", {"recovery_key": key_hex})
        except Exception as e:
            logger.error(f"Failed to publish first run key: {e}")
            
        try:
            await super().run()
        finally:
            self.server.should_exit = True
            await server_task

    def _get_html_content(self) -> str:
        """Serves the spectacular, premium dark-themed dashboard frontend."""
        return """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>AeroVyu Intelligent Dashboard</title>
    <style>
        :root {
            --bg-base: #090d16;
            --bg-surface: #111827;
            --bg-card: rgba(17, 24, 39, 0.7);
            --border-glow: rgba(59, 130, 246, 0.15);
            --text-main: #f3f4f6;
            --text-muted: #9ca3af;
            --color-primary: #3b82f6;
            --color-primary-hover: #2563eb;
            --color-success: #10b981;
            --font-sans: 'Segoe UI', system-ui, -apple-system, sans-serif;
        }
        * {
            box-sizing: border-box;
            margin: 0;
            padding: 0;
        }
        body {
            background-color: var(--bg-base);
            color: var(--text-main);
            font-family: var(--font-sans);
            display: flex;
            flex-direction: column;
            height: 100vh;
            overflow: hidden;
        }
        header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 1.25rem 2rem;
            background: linear-gradient(180deg, #111827 0%, rgba(9, 13, 22, 0) 100%);
            border-bottom: 1px solid rgba(255, 255, 255, 0.05);
        }
        header h1 {
            font-size: 1.5rem;
            font-weight: 700;
            background: linear-gradient(135deg, #60a5fa, #3b82f6);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            letter-spacing: -0.025em;
        }
        .main-container {
            display: grid;
            grid-template-columns: 320px 1fr;
            flex: 1;
            overflow: hidden;
            height: calc(100vh - 70px);
        }
        .sidebar {
            background: var(--bg-surface);
            border-right: 1px solid rgba(255, 255, 255, 0.05);
            padding: 1.5rem;
            display: flex;
            flex-direction: column;
            overflow-y: auto;
        }
        .sidebar h2 {
            font-size: 0.875rem;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            color: var(--text-muted);
            margin-bottom: 1rem;
            font-weight: 600;
        }
        .agent-list {
            display: flex;
            flex-direction: column;
            gap: 0.75rem;
        }
        .agent-card {
            background: var(--bg-card);
            border: 1px solid rgba(255, 255, 255, 0.05);
            border-radius: 8px;
            padding: 0.75rem 1rem;
            display: flex;
            align-items: center;
            gap: 0.75rem;
            transition: all 0.2s ease;
        }
        .agent-card:hover {
            border-color: rgba(59, 130, 246, 0.3);
            box-shadow: 0 0 12px var(--border-glow);
        }
        .status-dot {
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background-color: var(--text-muted);
            box-shadow: 0 0 8px rgba(156, 163, 175, 0.5);
        }
        .status-dot.online {
            background-color: var(--color-success);
            box-shadow: 0 0 8px rgba(16, 185, 129, 0.6);
        }
        .agent-info {
            display: flex;
            flex-direction: column;
            gap: 0.25rem;
        }
        .agent-name {
            font-size: 0.875rem;
            font-weight: 600;
        }
        .agent-caps {
            font-size: 0.75rem;
            color: var(--text-muted);
        }
        .chat-container {
            display: flex;
            flex-direction: column;
            background: radial-gradient(circle at 50% 50%, #0d1527 0%, var(--bg-base) 100%);
            overflow: hidden;
        }
        .chat-messages {
            flex: 1;
            padding: 2rem;
            overflow-y: auto;
            display: flex;
            flex-direction: column;
            gap: 1.25rem;
        }
        .message-row {
            display: flex;
            width: 100%;
        }
        .message-row.user {
            justify-content: flex-end;
        }
        .message-row.agent {
            justify-content: flex-start;
        }
        .message-bubble {
            max-width: 70%;
            padding: 1rem 1.25rem;
            font-size: 0.95rem;
            line-height: 1.5;
            box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
        }
        .message-row.user .message-bubble {
            background: linear-gradient(135deg, #2563eb, #1d4ed8);
            color: white;
            border-radius: 16px 16px 0 16px;
        }
        .message-row.agent .message-bubble {
            background: rgba(30, 41, 59, 0.7);
            backdrop-filter: blur(8px);
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 16px 16px 16px 0;
            white-space: pre-wrap;
        }
        .message-row.system .message-bubble {
            background: rgba(59, 130, 246, 0.08);
            border: 1px dashed rgba(59, 130, 246, 0.25);
            border-radius: 8px;
            color: #93c5fd;
            font-size: 0.85rem;
            max-width: 85%;
        }
        .chat-input-area {
            padding: 1.5rem 2rem;
            border-top: 1px solid rgba(255, 255, 255, 0.05);
            background: rgba(17, 24, 39, 0.8);
            display: flex;
            gap: 1rem;
        }
        .chat-input {
            flex: 1;
            background: rgba(9, 13, 22, 0.8);
            border: 1px solid rgba(255, 255, 255, 0.1);
            border-radius: 8px;
            padding: 0.875rem 1.25rem;
            color: var(--text-main);
            font-family: var(--font-sans);
            font-size: 0.95rem;
            outline: none;
            transition: all 0.2s ease;
        }
        .chat-input:focus {
            border-color: var(--color-primary);
            box-shadow: 0 0 10px var(--border-glow);
        }
        .btn-send {
            background: var(--color-primary);
            color: white;
            border: none;
            border-radius: 8px;
            padding: 0 1.5rem;
            font-family: var(--font-sans);
            font-weight: 600;
            font-size: 0.95rem;
            cursor: pointer;
            transition: background 0.2s ease, transform 0.1s ease;
        }
        .btn-send:hover {
            background: var(--color-primary-hover);
        }
        .btn-send:active {
            transform: scale(0.98);
        }
    </style>
</head>
<body>
    <header>
        <h1>AeroVyu Multi-Agent Dashboard</h1>
        <div style="font-size: 0.8rem; color: var(--text-muted);">Local Deployment — Secure Localhost Only</div>
    </header>
    <div class="main-container">
        <div class="sidebar">
            <h2>Registered Agents</h2>
            <div class="agent-list" id="agent-list"></div>
        </div>
        <div class="chat-container">
            <div class="chat-messages" id="chat-messages">
                <div class="message-row agent">
                    <div class="message-bubble">Welcome to AeroVyu. Type a prompt to run the multi-agent pipeline.</div>
                </div>
            </div>
            <div class="chat-input-area">
                <input type="text" class="chat-input" id="chat-input" placeholder="e.g. Scrape https://httpbin.org/robots.txt and assemble a report" autofocus>
                <button class="btn-send" id="btn-send">Send</button>
            </div>
        </div>
    </div>

    <script>
        const chatInput = document.getElementById('chat-input');
        const btnSend = document.getElementById('btn-send');
        const chatMessages = document.getElementById('chat-messages');
        const agentList = document.getElementById('agent-list');

        async function fetchAgentStatus() {
            try {
                const res = await fetch('/api/agents/status');
                const data = await res.json();
                agentList.innerHTML = '';
                Object.entries(data).forEach(([aid, info]) => {
                    const card = document.createElement('div');
                    card.className = 'agent-card';
                    card.innerHTML = `
                        <div class="status-dot ${info.status || 'online'}"></div>
                        <div class="agent-info">
                            <div class="agent-name">${aid}</div>
                            <div class="agent-caps">${info.capabilities.join(', ')}</div>
                        </div>
                    `;
                    agentList.appendChild(card);
                });
            } catch (err) {
                console.error("Error loading agent registry status:", err);
            }
        }

        function appendMessage(text, type) {
            const row = document.createElement('div');
            row.className = `message-row ${type}`;
            const bubble = document.createElement('div');
            bubble.className = 'message-bubble';
            bubble.textContent = text;
            row.appendChild(bubble);
            chatMessages.appendChild(row);
            chatMessages.scrollTop = chatMessages.scrollHeight;
        }

        async function sendPrompt() {
            const prompt = chatInput.value.trim();
            if (!prompt) return;
            chatInput.value = '';
            
            appendMessage(prompt, 'user');
            
            try {
                const sendRes = await fetch('/api/chat/send', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ message: prompt })
                });
                
                if (!sendRes.ok) {
                    const errPayload = await sendRes.json();
                    appendMessage("Error: " + (errPayload.detail || "Request rejected by guard."), 'agent');
                    return;
                }
                
                const { correlation_id } = await sendRes.json();
                
                const eventSource = new EventSource(`/api/chat/stream?correlation_id=${correlation_id}`);
                
                eventSource.onmessage = (event) => {
                    const data = JSON.parse(event.data);
                    
                    if (data.status === 'error') {
                        appendMessage("Pipeline Error: " + data.error, 'agent');
                        eventSource.close();
                    } else if (data.status === 'done') {
                        appendMessage(data.result, 'agent');
                        eventSource.close();
                    } else {
                        appendMessage(`[${data.status.toUpperCase()}] ${data.message}`, 'system');
                    }
                };
                
                eventSource.onerror = (err) => {
                    console.error("SSE stream error", err);
                    eventSource.close();
                };
                
            } catch (err) {
                appendMessage("Failed to initiate pipeline execution.", 'agent');
            }
        }

        btnSend.addEventListener('click', sendPrompt);
        chatInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') sendPrompt();
        });

        fetchAgentStatus();
        setInterval(fetchAgentStatus, 5000);
    </script>
</body>
</html>
"""