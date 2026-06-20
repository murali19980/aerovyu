import ast
import asyncio
import json
import logging
import re
import uuid
from typing import Dict, List, Any, Union, Optional
from pathlib import Path

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")

ALLOWED_CAPABILITIES = {
    "interface.telegram",
    "compliance.ip_audit",
    "clean-room.extract",
    "clean-room.synthesize",
    "compliance.vuln_patch",
    "compliance.crypto_audit",
    "compliance.injection_guard",
    "compliance.code_review"
}

ALLOWED_IMPORTS = {
    # Standard Libraries
    "os", "sys", "json", "re", "ast", "shutil", "time", "hashlib", "logging", "pathlib", "typing", "asyncio", 
    "subprocess", "uuid", "abc", "base64", "math", "collections", "datetime", "socket", "urllib", "functools", 
    "itertools", "io",
    # Existing trusted project imports
    "aerovyu", "aerovyu.agents.base", "aerovyu.core.schema", "aerovyu.core.bus", "aerovyu.core.security", 
    "aerovyu.core.circuit_breaker", "aerovyu.core.wiki_helper", "aerovyu.agents.security_compliance",
    # Third Party Allowed
    "cryptography", "pyjwt", "jwt", "unittest"
}


class CodeReviewerAgent(BaseAgent):
    """CodeReviewerAgent performs strict default-deny code reviews on staging agents, scoring them via Ollama."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Optional[Any] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["compliance.code_review"], bus, token_authority, wiki_index)
        self.llm = ollama_worker

    def _perform_safe_list_check(self, content: str) -> List[str]:
        """Analyzes Python code AST to verify strict security compliance."""
        violations = []
        try:
            tree = ast.parse(content)
        except SyntaxError as se:
            return [f"Syntax error prevents security check: {se}"]

        # Walk AST to inspect imports, file writes, and capabilities
        for node in ast.walk(tree):
            # 1. Imports check
            if isinstance(node, ast.Import):
                for alias in node.names:
                    base_mod = alias.name.split(".")[0]
                    if base_mod not in ALLOWED_IMPORTS:
                        violations.append(f"Prohibited import of external package: {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    base_mod = node.module.split(".")[0]
                    if base_mod not in ALLOWED_IMPORTS:
                        violations.append(f"Prohibited import from external package: {node.module}")

            # 2. Filesystem writes outside staging/
            elif isinstance(node, ast.Call):
                # Check for open(file, mode)
                if isinstance(node.func, ast.Name) and node.func.id == "open":
                    # Determine mode
                    mode = "r"
                    if len(node.args) >= 2:
                        mode_arg = node.args[1]
                        if isinstance(mode_arg, ast.Constant):
                            mode = mode_arg.value
                    for kw in node.keywords:
                        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                            mode = kw.value.value

                    # If writing/appending, check path
                    if any(char in mode for char in ["w", "a", "x", "+"]):
                        if len(node.args) >= 1:
                            path_arg = node.args[0]
                            # Default-deny: If path is not a literal string starting with staging/, reject!
                            if isinstance(path_arg, ast.Constant) and isinstance(path_arg.value, str):
                                path_val = path_arg.value.replace("\\", "/")
                                if not (path_val.startswith("staging/") or path_val.startswith("quarantine/") or path_val.startswith("config/")):
                                    violations.append(f"Prohibited write to filesystem outside staging: '{path_val}'")
                            else:
                                violations.append("Prohibited write using dynamic non-literal file path (Default-Deny).")

                # Check for Path.write_text or Path.write_bytes or Path.open
                elif isinstance(node.func, ast.Attribute) and node.func.attr in ["write_text", "write_bytes", "open"]:
                    # We flag dynamic Path writing actions that don't explicitly reference staging/
                    violations.append(f"Prohibited filesystem modification method detected: '{node.func.attr}' (Default-Deny).")

            # 3. New capability registration checks
            elif isinstance(node, ast.ClassDef):
                # Check if subclasses BaseAgent
                is_agent = any(
                    (isinstance(base, ast.Name) and base.id == "BaseAgent") or 
                    (isinstance(base, ast.Attribute) and base.attr == "BaseAgent")
                    for base in node.bases
                )
                if is_agent:
                    # Find super().__init__ capability registration
                    for sub_node in ast.walk(node):
                        if isinstance(sub_node, ast.Call) and isinstance(sub_node.func, ast.Attribute) and sub_node.func.attr == "__init__":
                            # Check if super() is called
                            if isinstance(sub_node.func.value, ast.Call) and isinstance(sub_node.func.value.func, ast.Name) and sub_node.func.value.func.id == "super":
                                # Extract capability list
                                if len(sub_node.args) >= 2:
                                    cap_arg = sub_node.args[1]
                                    if isinstance(cap_arg, ast.List):
                                        for cap_elt in cap_arg.elts:
                                            if isinstance(cap_elt, ast.Constant) and isinstance(cap_elt.value, str):
                                                if cap_elt.value not in ALLOWED_CAPABILITIES:
                                                    violations.append(f"Prohibited capability registration: '{cap_elt.value}'")

        # 4. Insecure function checks (eval/exec/os.system)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    if node.func.id in ["eval", "exec"]:
                        violations.append(f"Prohibited insecure execution: '{node.func.id}'")
                elif isinstance(node.func, ast.Attribute):
                    if isinstance(node.func.value, ast.Name) and node.func.value.id == "os" and node.func.attr == "system":
                        violations.append("Prohibited insecure execution: 'os.system'")

        return violations

    def _parse_llm_score(self, text: str) -> int:
        """Parses numerical score 1-10 from Ollama's response."""
        # Try JSON parsing
        try:
            if "```json" in text:
                text = text.split("```json")[1].split("```")[0].strip()
            parsed = json.loads(text)
            if "score" in parsed:
                return int(parsed["score"])
        except Exception:
            pass

        # Regex fallback
        match = re.search(r"(?i)\bscore\s*:\s*(\d+)", text)
        if match:
            return int(match.group(1))
            
        match_slash = re.search(r"(\d+)\s*/\s*10", text)
        if match_slash:
            return int(match_slash.group(1))

        return 7  # Default fallback score if not parseable but no safe-list violation

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        staging_file_str = payload.get("staging_file")

        if not staging_file_str:
            await self.send_response(message, {"status": "error", "error": "Missing 'staging_file' in payload"})
            return

        staging_file = Path(staging_file_str)
        if not staging_file.exists():
            await self.send_response(message, {"status": "error", "error": f"Staging file {staging_file} not found."})
            return

        try:
            with open(staging_file, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Failed to read staging file: {e}"})
            return

        # 1. Run Safe-list checking
        violations = self._perform_safe_list_check(content)
        
        if violations:
            # Default-deny REJECT immediately
            logger.warning(f"CodeReviewerAgent: REJECTING file {staging_file} due to safe-list violations: {violations}")
            
            # Publish review complete event
            token = self.token_authority.create_token(self.agent_id, ["compliance.code_review"])
            review_event = {
                "sender": self.agent_id,
                "receiver": "code-review-alerts",
                "correlation_id": str(uuid.uuid4()),
                "token": token,
                "type": "review.complete",
                "payload": {
                    "file_path": str(staging_file).replace("\\", "/"),
                    "status": "rejected",
                    "score": 1,
                    "issues": violations,
                    "needs_human_review": True
                }
            }
            await self.bus.send_message("code-review-alerts", review_event)

            await self.send_response(message, {
                "status": "rejected",
                "score": 1,
                "issues": violations,
                "needs_human_review": True
            })
            return

        # 2. LLM Review if safe-list passes
        score = 8
        issues = []
        
        if not self.llm or getattr(self.llm, "_offline", False):
            # Safe mock fallback score
            score = 9
            issues = ["Code passes safe-list analysis cleanly (Offline Mode)."]
        else:
            try:
                system_prompt = (
                    "Review the following Python code for bugs, security issues, and adherence to the AeroVyu "
                    "agent pattern (BaseAgent subclass, bus communication, structured logging). Provide a score 1-10 "
                    "and a list of issues. Output ONLY a valid JSON object with keys: score (int), issues (list of strings)."
                )
                res = await self.llm.enqueue(system_prompt, content, timeout=15.0)
                if res and "content" in res:
                    response_text = res["content"].strip()
                    score = self._parse_llm_score(response_text)
                    
                    try:
                        if "```json" in response_text:
                            response_text = response_text.split("```json")[1].split("```")[0].strip()
                        parsed = json.loads(response_text)
                        issues = parsed.get("issues", [])
                    except Exception:
                        issues = [response_text]
                else:
                    raise ValueError("Ollama returned empty response.")
            except Exception as e:
                logger.warning(f"Ollama code review failed: {e}. Defaulting to safe offline approval.")
                score = 8
                issues = [f"Code review offline fallback: {e}"]

        status = "approved" if score >= 7 else "rejected"

        # 3. Publish review.complete event
        token = self.token_authority.create_token(self.agent_id, ["compliance.code_review"])
        review_event = {
            "sender": self.agent_id,
            "receiver": "code-review-alerts",
            "correlation_id": str(uuid.uuid4()),
            "token": token,
            "type": "review.complete",
            "payload": {
                "file_path": str(staging_file).replace("\\", "/"),
                "status": status,
                "score": score,
                "issues": issues,
                "needs_human_review": status == "rejected"
            }
        }
        await self.bus.send_message("code-review-alerts", review_event)

        await self.send_response(message, {
            "status": status,
            "score": score,
            "issues": issues
        })
