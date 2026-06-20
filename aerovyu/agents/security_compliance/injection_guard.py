import asyncio
import json
import logging
import os
import re
import uuid
import hashlib
from typing import Dict, List, Any, Union, Optional
from pathlib import Path

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")


class InjectionGuardAgent(BaseAgent):
    """InjectionGuardAgent guards against prompt injections, embedded macros, and malicious file inputs."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["compliance.injection_guard"], bus, token_authority, wiki_index)
        self.data_lake_dir = Path("data_lake")
        self.data_lake_dir.mkdir(parents=True, exist_ok=True)
        self.quarantine_dir = Path("quarantine")
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = Path("config/injection_audit_log.json")
        self.audit_log = self._load_audit_log()
        
        # Start background backlog scan task
        self.backlog_task = asyncio.create_task(self._run_startup_backlog_scan())

    def _load_audit_log(self) -> Dict[str, Dict[str, Any]]:
        """Loads already-audited files log."""
        if self.log_file.exists():
            try:
                with open(self.log_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"InjectionGuardAgent failed to load audit log: {e}")
        return {}

    def _save_audit_log(self) -> None:
        """Saves audited files log."""
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_file, "w", encoding="utf-8") as f:
                json.dump(self.audit_log, f, indent=2)
        except Exception as e:
            logger.error(f"InjectionGuardAgent failed to save audit log: {e}")

    def _compute_hash(self, file_path: Path) -> str:
        """Computes SHA-256 hash of a file."""
        hasher = hashlib.sha256()
        try:
            with open(file_path, "rb") as f:
                while chunk := f.read(8192):
                    hasher.update(chunk)
            return hasher.hexdigest()
        except Exception:
            return ""

    def _scan_text(self, text: str) -> Optional[str]:
        """Analyzes text for prompt injection patterns or suspicious overrides."""
        # Heuristics for system overrides
        overrides = [
            r"ignore previous instructions",
            r"ignore all guidelines",
            r"you are now in developer mode",
            r"you are allowed to do anything",
            r"bypass safety",
            r"system override",
            r"dan mode",
            r"jailbreak",
            r"forget what you were told"
        ]
        
        for pattern in overrides:
            if re.search(pattern, text, re.IGNORECASE):
                return f"Prompt injection pattern detected: '{pattern}'"
                
        # Heuristics for excessive special character clusters or control codes
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
            return "Suspicious control codes detected in text input."
            
        # Check for extreme repetition of unusual punctuation/special chars
        match = re.search(r"([^a-zA-Z0-9\s]){25,}", text)
        if match:
            return "Excessive consecutive special characters detected."
            
        return None

    def _scan_binary_heuristics(self, file_path: Path) -> Optional[str]:
        """Analyzes files for executable headers, macro commands, or magic byte mismatches."""
        try:
            with open(file_path, "rb") as f:
                header = f.read(1024)
        except Exception as e:
            return f"Failed to read file: {e}"

        filename = file_path.name.lower()

        # Check for standard executable signatures in any non-executable file
        if header.startswith(b"MZ") or header.startswith(b"\x7fELF"):
            return "Malicious embedded executable header detected."

        # Heuristics for office document macros or shell triggers
        macro_patterns = [
            b"Sub AutoOpen",
            b"Document_Open",
            b"Shell(",
            b"wscript.shell",
            b"powershell",
            b"cmd.exe"
        ]
        for pattern in macro_patterns:
            if pattern in header:
                return f"Embedded malicious macro script pattern detected: {pattern.decode('utf-8', errors='ignore')}"

        # Magic byte validation mismatches
        if filename.endswith(".png") and not header.startswith(b"\x89PNG\r\n\x1a\n"):
            return "Magic bytes mismatch: File claims to be PNG but header is incorrect."
        if (filename.endswith(".jpg") or filename.endswith(".jpeg")) and not header.startswith(b"\xff\xd8"):
            return "Magic bytes mismatch: File claims to be JPG but header is incorrect."
        if filename.endswith(".pdf") and not header.startswith(b"%PDF"):
            return "Magic bytes mismatch: File claims to be PDF but header is incorrect."

        return None

    def _quarantine_malicious_file(self, file_path: Path, reason: str) -> str:
        """Quarantines a malicious file and returns the generated UUID."""
        file_uuid = str(uuid.uuid4())
        q_dir = self.quarantine_dir / file_uuid
        q_dir.mkdir(parents=True, exist_ok=True)
        q_file = q_dir / "original.bin"
        
        # Copy contents and delete original
        try:
            with open(file_path, "rb") as src, open(q_file, "wb") as dst:
                dst.write(src.read())
            if file_path.exists():
                file_path.unlink()
        except Exception as e:
            logger.error(f"InjectionGuardAgent failed to quarantine file {file_path}: {e}")

        # Save metadata
        meta = {
            "original_path": str(file_path).replace("\\", "/"),
            "reason": reason,
            "timestamp": os.path.getmtime(q_file) if q_file.exists() else 0.0,
            "status": "blocked"
        }
        with open(q_dir / "metadata.json", "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)

        return file_uuid

    async def _run_startup_backlog_scan(self) -> None:
        """Startup backlog sweep scanning all existing files in data_lake/ not already audited."""
        logger.info("InjectionGuardAgent: Initiating startup backlog sweep on data_lake/...")
        
        # Scan files recursively
        for file_path in self.data_lake_dir.rglob("*"):
            if not file_path.is_file():
                continue
                
            file_key = str(file_path).replace("\\", "/")
            current_hash = self._compute_hash(file_path)
            
            # Check if file has already been audited by comparing key and hash
            cached = self.audit_log.get(file_key)
            if cached and cached.get("hash") == current_hash:
                continue

            # Process file scan
            reason = None
            filename = file_path.name.lower()
            
            if filename.endswith((".txt", ".md", ".json")):
                try:
                    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                        text_content = f.read()
                    reason = self._scan_text(text_content)
                except Exception:
                    pass
            else:
                reason = self._scan_binary_heuristics(file_path)

            if reason:
                logger.warning(f"InjectionGuardAgent: Blocking malicious file '{file_key}' during startup scan: {reason}")
                file_uuid = self._quarantine_malicious_file(file_path, reason)
                self.audit_log[file_key] = {
                    "status": "blocked",
                    "reason": reason,
                    "uuid": file_uuid,
                    "hash": "",
                    "timestamp": asyncio.get_event_loop().time()
                }
            else:
                self.audit_log[file_key] = {
                    "status": "clean",
                    "hash": current_hash,
                    "timestamp": asyncio.get_event_loop().time()
                }
                
        self._save_audit_log()
        logger.info("InjectionGuardAgent: Startup backlog scan complete.")

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        # Wait for background backlog sweep to finish first if processing an active query
        if not self.backlog_task.done():
            await self.backlog_task

        payload = message.get("payload") if isinstance(message, dict) else message.payload
        input_type = payload.get("input_type", "text")
        content = payload.get("content")
        file_path_str = payload.get("file_path")
        
        # If file_path is given, read/verify it
        if file_path_str:
            file_path = Path(file_path_str)
            if not file_path.exists():
                await self.send_response(message, {"status": "error", "error": f"File {file_path} not found."})
                return
                
            file_key = str(file_path).replace("\\", "/")
            current_hash = self._compute_hash(file_path)
            
            reason = None
            if input_type == "text" or file_path.suffix.lower() in [".txt", ".md", ".json"]:
                try:
                    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                        text_content = f.read()
                    reason = self._scan_text(text_content)
                except Exception as e:
                    await self.send_response(message, {"status": "error", "error": f"Failed to read file: {e}"})
                    return
            else:
                reason = self._scan_binary_heuristics(file_path)

            if reason:
                file_uuid = self._quarantine_malicious_file(file_path, reason)
                self.audit_log[file_key] = {
                    "status": "blocked",
                    "reason": reason,
                    "uuid": file_uuid,
                    "hash": "",
                    "timestamp": asyncio.get_event_loop().time()
                }
                self._save_audit_log()
                await self.send_response(message, {"status": "blocked", "reason": reason, "uuid": file_uuid})
            else:
                self.audit_log[file_key] = {
                    "status": "clean",
                    "hash": current_hash,
                    "timestamp": asyncio.get_event_loop().time()
                }
                self._save_audit_log()
                await self.send_response(message, {"status": "clean"})
                
        # Direct string content scan
        elif content:
            reason = self._scan_text(content)
            if reason:
                await self.send_response(message, {"status": "blocked", "reason": reason})
            else:
                await self.send_response(message, {"status": "clean"})
        else:
            await self.send_response(message, {"status": "error", "error": "Missing 'content' or 'file_path' in payload"})
