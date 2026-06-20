import os
import re
import json
import uuid
import shutil
import time
import hashlib
import logging
from typing import Dict, List, Any, Union, Optional
from pathlib import Path

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")

# Scoped permissive and restrictive mappings
PERMISSIVE_IDENTIFIERS = {"MIT", "BSD", "Apache-2.0", "Apache", "ISC", "Unlicense"}
LICENSE_KEYWORDS = {
    "GPL": ["GPL", "General Public License"],
    "AGPL": ["AGPL", "GNU Affero"],
    "LGPL": ["LGPL", "Lesser General Public License"],
    "MPL": ["Mozilla Public License", "MPL"],
    "Apache": ["Apache License"],
    "MIT": ["MIT License", "Permission is hereby granted"],
    "BSD": ["BSD License", "Redistribution and use in source and binary forms"],
    "CC-BY-NC": ["Creative Commons Attribution-NonCommercial", "CC-BY-NC"],
    "CC-BY-SA": ["Creative Commons Attribution-ShareAlike", "CC-BY-SA"],
    "proprietary": ["All Rights Reserved", "Proprietary"]
}


class IPAuditorAgent(BaseAgent):
    """IPAuditorAgent audits files for license compliance, quarantining restrictive licenses and triggering clean-rooms."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["compliance.ip_audit"], bus, token_authority, wiki_index)
        self.quarantine_dir = Path("quarantine")
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
        self.audit_log_path = Path("config/audit_log.jsonl")

    def _log_audit(self, entry: Dict[str, Any]) -> None:
        """Appends an audit entry to the audit log."""
        try:
            self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.audit_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception as e:
            logger.error(f"IPAuditorAgent failed to write audit log: {e}")

    def _compute_hash(self, content: str) -> str:
        """Computes SHA-256 checksum of file content."""
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        
        # 1. Handle Human Override Restoration
        if "human_override" in payload:
            override_uuid = payload.get("uuid")
            new_tier = payload.get("new_tier")
            if not override_uuid or new_tier != "permissive":
                await self.send_response(message, {"status": "error", "error": "Invalid human override details"})
                return

            meta_file = self.quarantine_dir / override_uuid / "metadata.json"
            orig_bin = self.quarantine_dir / override_uuid / "original.bin"

            if not meta_file.exists() or not orig_bin.exists():
                await self.send_response(message, {"status": "error", "error": f"Quarantine directory for UUID {override_uuid} not found."})
                return

            with open(meta_file, "r", encoding="utf-8") as f:
                meta = json.load(f)

            orig_path = Path(meta["original_path"])
            orig_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(orig_bin, orig_path)

            logger.info(f"IPAuditorAgent: File {orig_path} restored from quarantine {override_uuid} by human override.")
            self._log_audit({
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "action": "restored",
                "uuid": override_uuid,
                "original_path": str(orig_path)
            })
            await self.send_response(message, {"status": "success", "action": "restored", "path": str(orig_path)})
            return

        # 2. Perform Standard File License Scan
        file_path_str = payload.get("file_path")
        if not file_path_str:
            await self.send_response(message, {"status": "error", "error": "Missing 'file_path' in payload"})
            return

        file_path = Path(file_path_str)
        content = payload.get("content")

        if content is None:
            if not file_path.exists():
                await self.send_response(message, {"status": "error", "error": f"File {file_path} not found."})
                return
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
            except Exception as e:
                await self.send_response(message, {"status": "error", "error": f"Failed to read file: {e}"})
                return

        # Tier 0: SPDX-first classification
        lines = content.splitlines()[:20]
        spdx_license = None
        for line in lines:
            match = re.search(r"SPDX-License-Identifier:\s*([\w\.\-]+)", line, re.IGNORECASE)
            if match:
                spdx_license = match.group(1).strip()
                break

        if spdx_license:
            is_permissive = any(spdx_license.lower().startswith(p.lower()) for p in PERMISSIVE_IDENTIFIERS)
            if is_permissive:
                audit_entry = {
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "file_path": str(file_path),
                    "action": "allow",
                    "license_detected": spdx_license,
                    "tier": "permissive",
                    "source": "spdx"
                }
                self._log_audit(audit_entry)
                await self.send_response(message, {"status": "success", "tier": "permissive", "action": "allow", "license_detected": spdx_license})
                return

        # Keywords scanning
        detected_license = None
        for lic, keywords in LICENSE_KEYWORDS.items():
            for kw in keywords:
                if re.search(r"\b" + re.escape(kw) + r"\b", content, re.IGNORECASE):
                    detected_license = lic
                    break
            if detected_license:
                break

        file_hash = self._compute_hash(content)
        file_uuid = str(uuid.uuid4())

        # If GPL/restrictive license detected -> quarantine and clean-room event
        if detected_license in ["GPL", "AGPL", "LGPL", "MPL", "CC-BY-NC", "CC-BY-SA", "proprietary"]:
            q_dir = self.quarantine_dir / file_uuid
            q_dir.mkdir(parents=True, exist_ok=True)
            q_file = q_dir / "original.bin"

            with open(q_file, "w", encoding="utf-8") as f:
                f.write(content)

            # Delete the original file to enforce quarantine
            if file_path.exists():
                file_path.unlink()

            meta = {
                "original_path": str(file_path),
                "license": detected_license,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "sha256": file_hash
            }
            with open(q_dir / "metadata.json", "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2)

            audit_entry = {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "file_path": str(file_path),
                "action": "quarantine",
                "uuid": file_uuid,
                "license_detected": detected_license,
                "tier": "restrictive"
            }
            self._log_audit(audit_entry)

            # Publish clean-room event directly to the extractor agent
            token = self.token_authority.create_token(self.agent_id, ["clean-room.extract"])
            cr_event = {
                "sender": self.agent_id,
                "receiver": "clean-room-extractor",
                "correlation_id": str(uuid.uuid4()),
                "token": token,
                "type": "clean-room.extract",
                "payload": {"uuid": file_uuid, "file_path": str(q_file)}
            }
            await self.bus.send_message("clean-room-extractor", cr_event)

            await self.send_response(message, {
                "status": "success",
                "tier": "restrictive",
                "action": "quarantine",
                "uuid": file_uuid,
                "license_detected": detected_license
            })

        # If no license or unknown -> quarantine without clean-room event
        else:
            q_dir = self.quarantine_dir / file_uuid
            q_dir.mkdir(parents=True, exist_ok=True)
            q_file = q_dir / "original.bin"

            with open(q_file, "w", encoding="utf-8") as f:
                f.write(content)

            # Delete the original file to enforce quarantine
            if file_path.exists():
                file_path.unlink()

            meta = {
                "original_path": str(file_path),
                "license": "unknown",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "sha256": file_hash
            }
            with open(q_dir / "metadata.json", "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2)

            audit_entry = {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "file_path": str(file_path),
                "action": "quarantine_await_human",
                "uuid": file_uuid,
                "license_detected": "unknown",
                "tier": "unknown"
            }
            self._log_audit(audit_entry)

            await self.send_response(message, {
                "status": "success",
                "tier": "unknown",
                "action": "quarantine_await_human",
                "uuid": file_uuid,
                "license_detected": "unknown"
            })
