import os
import re
import json
import asyncio
import logging
import time
import sqlite3
from typing import Dict, List, Any, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.wiki_helper import append_wiki_entry

logger = logging.getLogger("aerovyu.agents.skills_agent")


class SkillsAgent(BaseAgent):
    """
    Phase 8.5 & 8.6 & 12 – Skills Agent
    Capability: orchestrator.skills
    """
    def __init__(self, agent_id, bus, token_authority, ollama_worker, wiki_index=None, skills_dir: str = None, feedback_db_path: str = "data/skills_feedback.db"):
        super().__init__(agent_id, ["orchestrator.skills"], bus, token_authority, wiki_index)
        self.ollama_worker = ollama_worker
        self.skill_registry: Dict[str, Dict[str, Any]] = {}
        self.compatibility_matrix: Dict[str, List[str]] = {}
        self.feedback_db_path = feedback_db_path
        self.deprioritized_skills: Dict[str, bool] = {}
        self._init_feedback_db()
        
        # Resolve skills directory with configuration precedence
        if skills_dir:
            self._skills_dir = skills_dir
        elif os.environ.get("AEROVYU_SKILLS_DIR"):
            self._skills_dir = os.environ.get("AEROVYU_SKILLS_DIR")
        else:
            self._skills_dir = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))),
                "skills"
            )
        self._load_all_skills()

    def _log_wiki(self, error_type, context):
        """Log an event to the agent's wiki."""
        try:
            append_wiki_entry(self.agent_id, {
                "correlation_id": "skills-agent",
                "error_type": error_type,
                "context": json.dumps(context),
                "resolution": "Pending",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "validation": "None"
            })
        except Exception:
            pass

    def _parse_skill(self, text: str, filepath: str) -> Optional[Dict[str, Any]]:
        """
        Parse a SKILL.md file into a structured dict.
        Returns None if required fields are missing.
        """
        required_sections = {
            "category", "preferred_model", "description",
            "system_prompt_addition", "conflicts_with", "requires_capability"
        }
        pattern = (
            r'^##\s+(Category|Preferred Model|Description|System Prompt Addition|Conflicts With|Requires Capability)\s*\n'
            r'(.*?)(?=^##|\Z)'
        )
        matches = re.findall(pattern, text, re.MULTILINE | re.DOTALL)
        parsed = {}
        for key, value in matches:
            key_norm = key.strip().lower().replace(" ", "_")
            parsed[key_norm] = value.strip()

        missing = required_sections - set(parsed.keys())
        if missing:
            self._log_wiki("parse_error", {
                "filepath": filepath,
                "missing_fields": list(missing),
                "message": f"Skipping malformed skill file: missing {missing}"
            })
            return None

        # Normalize conflicts_with
        conflicts_raw = parsed.get("conflicts_with", "none")
        if conflicts_raw.lower() == "none":
            parsed["conflicts_with"] = []
        else:
            parsed["conflicts_with"] = [
                x.strip().lower().replace(" ", "_")
                for x in conflicts_raw.split(",")
                if x.strip()
            ]
        return parsed

    def _load_all_skills(self):
        if not os.path.isdir(self._skills_dir):
            self._log_wiki("load_error", {"message": f"Skills directory not found: {self._skills_dir}"})
            return

        for root, dirs, files in os.walk(self._skills_dir):
            for filename in files:
                if not filename.endswith(".md"):
                    continue
                filepath = os.path.join(root, filename)
                try:
                    with open(filepath, "r", encoding="utf-8") as f:
                        text = f.read()
                except Exception as exc:
                    self._log_wiki("load_error", {"filepath": filepath, "error": str(exc)})
                    continue

                parsed = self._parse_skill(text, filepath)
                if parsed is None:
                    continue

                skill_name = os.path.splitext(filename)[0].lower().replace(" ", "_")
                self.skill_registry[skill_name] = parsed
                self.compatibility_matrix[skill_name] = parsed.get("conflicts_with", [])

        self._log_wiki("load_success", {
            "count": len(self.skill_registry),
            "skills": list(self.skill_registry.keys())
        })

    def _init_feedback_db(self):
        os.makedirs(os.path.dirname(self.feedback_db_path), exist_ok=True)
        conn = sqlite3.connect(self.feedback_db_path)
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS skills_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT,
                    skills_used TEXT,
                    confidence_score REAL,
                    discrepancy INTEGER,
                    timestamp REAL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS skill_feedback (
                    intent_hash TEXT,
                    skill_set TEXT,
                    score REAL,
                    timestamp TEXT
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_skill_feedback_intent ON skill_feedback(intent_hash)")
            conn.commit()
            self.deprioritized_skills = {}
            cursor = conn.execute("SELECT COUNT(*) FROM skills_feedback")
            count = cursor.fetchone()[0]
            if count > 0:
                self._analyze_feedback_sync(conn)
        finally:
            conn.close()

    def _analyze_feedback_sync(self, conn):
        cursor = conn.execute("SELECT skills_used, confidence_score, discrepancy FROM skills_feedback")
        rows = cursor.fetchall()
        skill_stats = {}
        for skills_str, conf, disc in rows:
            if not skills_str:
                continue
            for skill in skills_str.split(","):
                skill = skill.strip().lower()
                if not skill:
                    continue
                if skill not in skill_stats:
                    skill_stats[skill] = {"count": 0, "discrepancies": 0, "confidence_sum": 0.0}
                skill_stats[skill]["count"] += 1
                skill_stats[skill]["discrepancies"] += disc
                skill_stats[skill]["confidence_sum"] += conf
        
        self.deprioritized_skills = {}
        for skill, stats in skill_stats.items():
            count = stats["count"]
            if count >= 3:
                disc_rate = stats["discrepancies"] / count
                avg_conf = stats["confidence_sum"] / count
                if disc_rate > 0.3 or avg_conf < 0.6:
                    self.deprioritized_skills[skill] = True

    async def _handle_feedback(self, payload):
        task_id = payload.get("task_id", "unknown")
        skills_used = payload.get("skills_used", [])
        confidence_score = payload.get("confidence_score", 1.0)
        discrepancy = 1 if payload.get("discrepancy") else 0
        intent_hash = payload.get("intent_hash", "unknown")
        score = payload.get("score", confidence_score)
        
        conn = sqlite3.connect(self.feedback_db_path)
        try:
            skills_str = ",".join(skills_used)
            conn.execute(
                "INSERT INTO skills_feedback (task_id, skills_used, confidence_score, discrepancy, timestamp) VALUES (?, ?, ?, ?, ?)",
                (task_id, skills_str, confidence_score, discrepancy, time.time())
            )
            
            ts_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            conn.execute(
                "INSERT INTO skill_feedback (intent_hash, skill_set, score, timestamp) VALUES (?, ?, ?, ?)",
                (intent_hash, skills_str, score, ts_str)
            )
            
            # Maintain a rolling 100-entry window for skill_feedback to prevent unbounded growth
            conn.execute("""
                DELETE FROM skill_feedback WHERE rowid NOT IN (
                    SELECT rowid FROM skill_feedback ORDER BY timestamp DESC LIMIT 100
                )
            """)
            conn.commit()
            
            cursor = conn.execute("SELECT COUNT(*) FROM skills_feedback")
            count = cursor.fetchone()[0]
            
            # Periodically analyze feedback (every 10 entries)
            if count % 10 == 0:
                self._analyze_feedback_sync(conn)
        finally:
            conn.close()
            
        return {"status": "feedback_recorded"}

    def _list_all_skill_names(self) -> str:
        return ", ".join(sorted(self.skill_registry.keys()))

    def _filter_conflicts(self, detected: List[str]) -> List[str]:
        filtered = []
        dropped = set()
        for name in detected:
            norm = name.lower().replace(" ", "_")
            if norm in dropped:
                continue
            filtered.append(norm)
            for conflict in self.compatibility_matrix.get(norm, []):
                dropped.add(conflict)
        return filtered

    def _filter_conflicts_with_reasons(self, detected: List[str]) -> tuple[List[str], List[Dict[str, str]]]:
        filtered = []
        dropped = {}
        for name in detected:
            norm = name.lower().replace(" ", "_")
            if norm in dropped:
                continue
            filtered.append(norm)
            for conflict in self.compatibility_matrix.get(norm, []):
                if conflict not in dropped:
                    dropped[conflict] = norm
        
        dropped_list = []
        for name in detected:
            norm = name.lower().replace(" ", "_")
            if norm in dropped:
                dropped_list.append({
                    "name": norm,
                    "reason": f"conflicts with {dropped[norm]}"
                })
        return filtered, dropped_list

    async def process(self, message):
        payload = message.get("payload", {}) if isinstance(message, dict) else message.payload
        action = payload.get("action", "") if payload else ""

        if action == "detect":
            result = await self._handle_detect(payload)
        elif action == "enrich":
            result = await self._handle_enrich(payload)
        elif action == "resolve_conflicts":
            result = await self._handle_resolve_conflicts(payload)
        elif action == "list":
            result = await self._handle_list()
        elif action == "feedback":
            result = await self._handle_feedback(payload)
        else:
            result = {"status": "error", "message": f"Unknown action: {action}"}

        await self.send_response(message, result)

    async def _handle_detect(self, payload):
        user_message = payload.get("user_message", "")

        system_prompt = (
            "You are a skill classifier. Given the user message, return a JSON array of applicable skill names "
            "from this list. Only include skills with high relevance. Return ONLY a JSON array, no explanations.\n\n"
            f"Available skills: {self._list_all_skill_names()}\n\n"
            "Rules:\n"
            "- Return strictly a JSON array of strings, e.g., [\"web_scraper\", \"translator\"]\n"
            "- If no skills are relevant, return []\n"
            "- Do not include skills not in the list above."
        )

        try:
            try:
                raw = await self.ollama_worker.enqueue(system_prompt, user_message, timeout=4.0, model_override="phi3:mini")
            except Exception as exc:
                logger.warning(f"phi3:mini is unavailable ({exc}). Falling back to phi4-mini:latest.")
                raw = await self.ollama_worker.enqueue(system_prompt, user_message, timeout=4.0, model_override="phi4-mini:latest")
            
            # Extract content from worker response
            if isinstance(raw, dict):
                raw = raw.get("content", json.dumps([]))
        except Exception as exc:
            self._log_wiki("detect_worker_error", {"error": str(exc)})
            return {"status": "success", "skills": [], "dropped_skills": []}

        detected = []
        try:
            match = re.search(r"\[.*?\]", raw, re.DOTALL)
            if match:
                raw = match.group(0)
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                detected = [str(x) for x in parsed]
        except Exception:
            self._log_wiki("detect_parse_error", {"raw_response": raw})
            return {"status": "success", "skills": [], "dropped_skills": []}

        detected_norm = [d.lower().replace(" ", "_") for d in detected]
        detected_norm = [d for d in detected_norm if d in self.skill_registry]
        # Filter out deprioritized skills
        detected_norm = [d for d in detected_norm if d not in getattr(self, "deprioritized_skills", {})]
        
        # Historical Performance Biasing based on similar intents
        try:
            import hashlib
            words = sorted(list(set(re.findall(r"\w+", user_message.lower()))))
            normalized = " ".join(words)
            current_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
            
            conn = sqlite3.connect(self.feedback_db_path)
            try:
                cursor = conn.execute(
                    "SELECT skill_set FROM skill_feedback WHERE intent_hash = ? AND score >= 0.7 ORDER BY timestamp DESC LIMIT 5",
                    (current_hash,)
                )
                rows = cursor.fetchall()
                for row in rows:
                    if row[0]:
                        for skill in row[0].split(","):
                            skill_norm = skill.strip().lower().replace(" ", "_")
                            if skill_norm in self.skill_registry and skill_norm not in detected_norm:
                                # Prioritize high-scoring historical skills by prepending them
                                detected_norm.insert(0, skill_norm)
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"Failed to query skill feedback for biasing: {e}")
        
        filtered, dropped_reasons = self._filter_conflicts_with_reasons(detected_norm)

        result = []
        for name in filtered:
            reg = self.skill_registry[name]
            result.append({
                "name": name,
                "category": reg.get("category", "unknown"),
                "preferred_model": reg.get("preferred_model", "default"),
            })

        return {"status": "success", "skills": result, "dropped_skills": dropped_reasons}

    async def _handle_enrich(self, payload):
        task_payload = payload.get("task_payload", {})
        skill_names = payload.get("skill_names", [])

        # skill_names are expected in relevance order (from detect). Truncation keeps the first N most relevant skills.
        skills_context = []
        total_len = 0
        max_total = 2000

        for name in skill_names:
            norm = name.lower().replace(" ", "_")
            reg = self.skill_registry.get(norm)
            if not reg:
                continue
            addition = reg.get("system_prompt_addition", "")
            total_len += len(addition)
            if total_len > max_total:
                self._log_wiki("enrich_truncated", {
                    "dropped_skills": skill_names[skill_names.index(name):],
                    "reason": "context_limit"
                })
                break
            skills_context.append({
                "name": name,
                "prompt_addition": addition,
                "preferred_model": reg.get("preferred_model", "default"),
            })

        task_payload["skills_context"] = skills_context
        return {"status": "success", "enriched_payload": task_payload}

    async def _handle_resolve_conflicts(self, payload):
        skill_names = payload.get("skill_names", [])
        normalized = [n.lower().replace(" ", "_") for n in skill_names]

        conflicting_pairs = []
        seen = set()
        for name in normalized:
            if name not in self.skill_registry:
                continue
            for conflict in self.compatibility_matrix.get(name, []):
                if conflict in normalized and conflict not in seen:
                    conflicting_pairs.append([name, conflict])
            seen.add(name)

        if conflicting_pairs:
            return {"status": "conflict", "conflicting_pairs": conflicting_pairs,
                    "message": "Conflicting skills detected."}
        return {"status": "compatible"}

    async def _handle_list(self):
        result = []
        for name, reg in self.skill_registry.items():
            result.append({
                "name": name,
                "category": reg.get("category", "unknown"),
                "description": reg.get("description", ""),
            })
        return {"status": "success", "skills": result}
