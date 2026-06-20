import asyncio
import json
import logging
import re
import hashlib
from typing import Dict, List, Any, Union, Optional
from pathlib import Path

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")


class CryptoAuditorAgent(BaseAgent):
    """CryptoAuditorAgent performs incremental scans of data_lake, encrypting unencrypted sensitive data using DataVault."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        data_vault: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["compliance.crypto_audit"], bus, token_authority, wiki_index)
        self.data_vault = data_vault
        self.data_lake_dir = Path("data_lake")
        self.data_lake_dir.mkdir(parents=True, exist_ok=True)
        self.hashes_file = Path("config/crypto_audit_hashes.json")
        self.file_hashes = self._load_hashes()

    def _load_hashes(self) -> Dict[str, str]:
        """Loads cached file hashes from config/crypto_audit_hashes.json."""
        if self.hashes_file.exists():
            try:
                with open(self.hashes_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"CryptoAuditorAgent failed to load hashes: {e}")
        return {}

    def _save_hashes(self) -> None:
        """Saves current file hashes to config/crypto_audit_hashes.json."""
        try:
            self.hashes_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.hashes_file, "w", encoding="utf-8") as f:
                json.dump(self.file_hashes, f, indent=2)
        except Exception as e:
            logger.error(f"CryptoAuditorAgent failed to save hashes: {e}")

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

    def _scan_sync(self, force_full_scan: bool) -> Dict[str, int]:
        """Synchronous implementation of the incremental scan to be run in a separate thread."""
        scanned_count = 0
        encrypted_count = 0
        
        # Patterns for passwords, tokens, API keys, private keys, PII (SSN, credit card)
        sensitive_patterns = [
            r"(?i)(password|secret|token|api_key|private_key|passphrase)\s*=\s*[\"']([^\"' ]{8,})[\"']",
            r"(?i)(password|secret|token|api_key|private_key|passphrase)\s*:\s*[\"']([^\"' ]{8,})[\"']",
            r"\b[0-9]{3}-[0-9]{2}-[0-9]{4}\b",  # SSN
            r"\b[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{4}\b"  # Credit Card
        ]

        # Traverse data_lake directory recursively
        for file_path in self.data_lake_dir.rglob("*"):
            if not file_path.is_file():
                continue
                
            file_key = str(file_path).replace("\\", "/")
            current_hash = self._compute_hash(file_path)
            
            # Incremental skip check
            if not force_full_scan and self.file_hashes.get(file_key) == current_hash:
                continue
                
            scanned_count += 1
            
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
            except Exception:
                continue

            # Check if file is already encrypted with DataVault
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict) and "ciphertext" in parsed and "nonce" in parsed:
                    # Already encrypted, cache and skip
                    self.file_hashes[file_key] = current_hash
                    continue
            except Exception:
                pass

            # Scan content for unencrypted sensitive patterns
            is_sensitive = False
            for pattern in sensitive_patterns:
                if re.search(pattern, content):
                    is_sensitive = True
                    break

            if is_sensitive:
                try:
                    # Encrypt using DataVault
                    encrypted_data = self.data_vault.encrypt(content)
                    
                    # Write encrypted json payload
                    with open(file_path, "w", encoding="utf-8") as f:
                        json.dump(encrypted_data, f, indent=2)
                        
                    # Recalculate hash of the newly encrypted file
                    new_hash = self._compute_hash(file_path)
                    self.file_hashes[file_key] = new_hash
                    encrypted_count += 1
                    logger.info(f"CryptoAuditorAgent: Encrypted sensitive file: {file_key}")
                except Exception as e:
                    logger.error(f"CryptoAuditorAgent failed to encrypt file {file_key}: {e}")
            else:
                # Safe unencrypted file, just cache the hash
                self.file_hashes[file_key] = current_hash

        # Flush updated hashes
        self._save_hashes()
        
        return {
            "files_scanned": scanned_count,
            "files_encrypted": encrypted_count
        }

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        force_full_scan = payload.get("force_full_scan", False) if payload else False
        
        # Execute recursive scan in thread pool to avoid blocking the event loop
        results = await asyncio.to_thread(self._scan_sync, force_full_scan)
        
        await self.send_response(message, {
            "status": "success",
            "files_scanned": results["files_scanned"],
            "files_encrypted": results["files_encrypted"]
        })
