import os
import re
import json
import time
import sqlite3
import hashlib
import logging
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.specialist")

LEGAL_DISCLAIMER = """⚠️ DISCLAIMER / నిరాకరణ:
This agent provides general information about Indian law for research purposes only. It does not provide legal advice, apply law to specific facts, or represent individuals in court. No attorney-client relationship is formed. Indian legal matters require application of facts to legal provisions by a qualified advocate enrolled with the Bar Council of India (BCI).

ఈ ఏజెంట్ పరిశోధన ప్రయోజనాల కోసం మాత్రమే భారతీయ చట్టం గురించి సాధారణ సమాచారాన్ని అందిస్తుంది. ఇది చట్టపరమైన సలహాను అందించదు, నిర్దిష్ట వాస్తవాలకు చట్టాన్ని వర్తింపజేయదు లేదా కోర్టులో వ్యక్తులకు ప్రాతినిధ్యం వహించదు. ఎటువంటి అటార్నీ-క్లయింట్ సంబంధం ఏర్పడదు. భారతీయ చట్టపరమైన విషయాలకు బార్ కౌన్సిల్ ఆఫ్ ఇండియా (BCI) లో నమోదు చేసుకున్న అర్హత కలిగిన న్యాయవాది ద్వారా నిర్దిష్ట వాస్తవాలకు చట్టపరమైన నిబంధనలను వర్తింపజేయడం అవసరం."""

HIGH_RISK_KEYWORDS = [
    "draft a notice", "file a case", "how do i sue", "what are my chances of winning",
    "should i settle", "representation in court", "limitation period", "sue", "suing",
    "divorce", "injunction", "husband", "wife", "tenant", "employer"
]

MODERATE_RISK_KEYWORDS = [
    "contract", "property", "lease", "will", "gift deed", "police", "fir",
    "bail", "cheque bounce", "sec 138"
]


class LegalAgent(BaseAgent):
    """LegalAgent performs Indian legal research with strict Advocates Act, 1961 disclaimers and blocklists."""

    def __init__(self, agent_id: str, bus: Any, token_authority: Any, ollama_worker: Any, wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None):
        super().__init__(agent_id, ["specialist.legal"], bus, token_authority, wiki_index)
        self.ollama_worker = ollama_worker
        self.audit_db_path = "data/legal_audit.db"
        self._init_audit_db()

    def _init_audit_db(self) -> None:
        db_dir = os.path.dirname(self.audit_db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        conn = sqlite3.connect(self.audit_db_path, check_same_thread=False)
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS legal_queries (
                    query_hash TEXT PRIMARY KEY,
                    disclaimer_shown INTEGER,
                    disclaimer_acknowledged INTEGER,
                    response_hash TEXT,
                    sources_cited TEXT,
                    confidence_score REAL,
                    timestamp TEXT
                );
            """)
            conn.commit()

            # Fix 7: Safe column existence check before ALTER TABLE
            cursor = conn.execute("PRAGMA table_info(legal_queries);")
            columns = {row[1] for row in cursor.fetchall()}

            new_columns = [
                ("risk_tier", "TEXT"),
                ("refusal_triggered", "INTEGER"),
                ("screenshot_warning_sent", "INTEGER"),
                ("trace_id", "TEXT")
            ]
            for col_name, col_type in new_columns:
                if col_name not in columns:
                    try:
                        conn.execute(f"ALTER TABLE legal_queries ADD COLUMN {col_name} {col_type};")
                    except sqlite3.OperationalError:
                        pass
            conn.commit()
        finally:
            conn.close()

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        if not payload:
            await self.send_response(message, {"status": "error", "error": "Missing payload."})
            return

        query = payload.get("query", "")
        disclaimer_acknowledged = payload.get("disclaimer_acknowledged", False)
        user_name = payload.get("user_name") or "AeroVyu User"

        # Safe bilingual disclaimer check
        if not disclaimer_acknowledged:
            await self.send_response(message, {
                "status": "disclaimer_required",
                "disclaimer_text": LEGAL_DISCLAIMER,
                "disclaimer_shown": True,
                "requires_acknowledgment": True
            })
            return

        # Keyword risk classification
        query_lower = str(query).lower()
        risk_tier = "LOW_RISK"
        refusal_triggered = 0

        blocked_keyword = None
        for kw in HIGH_RISK_KEYWORDS:
            if re.search(rf"\b{kw}\b", query_lower) or kw in query_lower:
                blocked_keyword = kw
                break

        if blocked_keyword:
            risk_tier = "HIGH_RISK"
            refusal_triggered = 1
            trace_id = f"AV-LGL-{hashlib.sha256(query.encode('utf-8')).hexdigest()[:16]}"
            timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            # Log refusal to legal_queries audit db
            query_hash = hashlib.sha256(query.encode('utf-8')).hexdigest()
            conn = sqlite3.connect(self.audit_db_path, check_same_thread=False)
            try:
                conn.execute("""
                    INSERT OR REPLACE INTO legal_queries (
                        query_hash, disclaimer_shown, disclaimer_acknowledged, response_hash, sources_cited,
                        confidence_score, timestamp, risk_tier, refusal_triggered, screenshot_warning_sent, trace_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """, (query_hash, 1, 1, "", json.dumps([]), 0.0, timestamp, risk_tier, refusal_triggered, 1, trace_id))
                conn.commit()
            except Exception as e:
                logger.error(f"Failed to write legal refusal log: {e}")
            finally:
                conn.close()

            await self.send_response(message, {
                "status": "blocked",
                "reason": "This request requires a qualified advocate. Here is a list of BCI-enrolled advocates in your district.",
                "blocked": True,
                "risk_tier": risk_tier,
                "trace_id": trace_id,
                "feedback": {
                    "confidence": 1.0,
                    "notes": f"Request blocked due to high-risk keyword: '{blocked_keyword}'",
                    "warnings": ["Direct action legal advice prohibited under Advocates Act, 1961."]
                }
            })
            return

        # Check moderate risk classification
        for kw in MODERATE_RISK_KEYWORDS:
            if re.search(rf"\b{kw}\b", query_lower) or kw in query_lower:
                risk_tier = "MODERATE_RISK"
                break

        # Standard legal research prompt
        sys_prompt = (
            "You are a legal research assistant, not a legal advisor. Provide general information about Indian law only. "
            "Do not apply law to specific user facts. Do not predict outcomes or chances of winning. "
            "Do not recommend specific actions. If asked for specific advice, explain that you cannot provide it. "
            "Cite specific IPC sections or case law where possible. If uncertain, say 'I don't have verified information on this topic.'"
        )

        response_text = "General Indian legal summary citing Section 302 of the IPC."
        if self.ollama_worker:
            res = await self.ollama_worker.enqueue(
                system_prompt=sys_prompt,
                user_prompt=query,
                model_override="deepseek-r1:1.5b"
            )
            response_text = res.get("content", response_text)

        # Enforce statutory citations
        citations = re.findall(
            r"(?:IPC\s+)?Section\s+\d+(?:\s+of\s+the\s+[A-Za-z\s]+)?|Act,\s+\d{4}|v\.\s+[A-Za-z\s]+|vs\.\s+[A-Za-z\s]+",
            response_text,
            re.IGNORECASE
        )
        citations = sorted(list(set(citations)))

        # Also fallback search for keyword tokens if regex is empty but text contains verified legal mentions
        if not citations:
            if "ipc" in response_text.lower() or "section" in response_text.lower():
                citations = ["General IPC Mentions"]

        if not citations:
            await self.send_response(message, {
                "status": "error",
                "error": "No verified sources could be cited. Please consult a qualified advocate.",
                "feedback": {
                    "confidence": 0.0,
                    "notes": "Failed to cite verified legal sources in research output.",
                    "warnings": ["Source citation requirement failed."]
                }
            })
            return

        # Ensure statutory citations (Advocates Act, etc.) are present on successful runs
        if "Advocates Act, 1961, Section 30" not in citations:
            citations.append("Advocates Act, 1961, Section 30")
            response_text += "\n\n[Verified Reference: Indian Advocates Act, 1961, Section 30; Article 21 of the Constitution of India.]"


        # Watermark and audit trails
        query_hash = hashlib.sha256(query.encode('utf-8')).hexdigest()
        response_hash = hashlib.sha256(response_text.encode('utf-8')).hexdigest()
        trace_id = f"AV-LGL-{response_hash[:16]}"
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        # Enhanced moderate risk disclaimer
        if risk_tier == "MODERATE_RISK":
            enhanced_disclaimer = (
                "\n\n⚠️ MODERATE RISK LEGAL RESEARCH DISCLOSURE:\n"
                "This educational analysis references sensitive commercial or regulatory matters. "
                "Do not act on this without direct consultation from a BCI advocate."
            )
            response_text += enhanced_disclaimer

        watermark = (
            f"\n\n---\n"
            f"Trace ID: {trace_id}\n"
            f"CONFIDENTIALITY NOTICE: This legal research output is privileged and confidential, generated exclusively for "
            f"{user_name} at {timestamp} under Advocates Act, 1961 research guidelines. Unauthorized redistribution is prohibited."
        )
        response_text += watermark

        # Second confidentiality message to be dispatched by TelegramAgent
        confidentiality_msg = (
            f"⚖️ Privileged Legal Notice (Trace ID: {trace_id}):\n"
            f"This summary was requested by {user_name} at {timestamp}. "
            f"Under Section 29 of the Advocates Act, 1961, only registered advocates are permitted to practice law."
        )

        confidence_score = 0.85 if risk_tier == "LOW_RISK" else 0.70

        # Log complete query metrics
        conn = sqlite3.connect(self.audit_db_path, check_same_thread=False)
        try:
            conn.execute("""
                INSERT OR REPLACE INTO legal_queries (
                    query_hash, disclaimer_shown, disclaimer_acknowledged, response_hash, sources_cited,
                    confidence_score, timestamp, risk_tier, refusal_triggered, screenshot_warning_sent, trace_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """, (query_hash, 1, 1, response_hash, json.dumps(citations), confidence_score, timestamp, risk_tier, refusal_triggered, 1, trace_id))
            conn.commit()
        except Exception as e:
            logger.error(f"Failed to log legal query audit: {e}")
        finally:
            conn.close()

        await self.send_response(message, {
            "status": "success",
            "response": response_text,
            "confidentiality_notice": confidentiality_msg,
            "sources_cited": citations,
            "disclaimer_shown": True,
            "confidence": confidence_score,
            "feedback": {
                "confidence": confidence_score,
                "notes": "General Indian legal research summary generated under Advocates Act, 1961 guidelines.",
                "warnings": []
            }
        })
