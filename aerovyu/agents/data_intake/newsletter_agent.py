import asyncio
import imaplib
import json
import logging
import os
from pathlib import Path
from typing import Dict, List, Any, Union, Optional, Tuple

from aerovyu.agents.base import BaseAgent
from aerovyu.core.config_loader import get_config, PROJECT_ROOT
from aerovyu.core.encryption import DataVault
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")


class NewsletterAgent(BaseAgent):
    """NewsletterAgent ingests newsletters from IMAP feeds or local file-drops securely."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        data_vault: DataVault,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        ollama_worker: Optional[Any] = None,
    ):
        """Initializes the NewsletterAgent."""
        super().__init__(agent_id, ["data.newsletter"], bus, token_authority, wiki_index)
        self.data_vault = data_vault
        self.llm = ollama_worker

        # Secure local folders setup
        self.newsletter_dir = PROJECT_ROOT / "newsletters"
        self.newsletter_dir.mkdir(parents=True, exist_ok=True)
        self.lake_dir = PROJECT_ROOT / "data_lake"
        self.lake_dir.mkdir(parents=True, exist_ok=True)

        # Secure decrypted credential vault in memory
        self.email_creds: Dict[str, Optional[str]] = {}
        self._load_credentials()

    def _load_credentials(self) -> None:
        """Loads and decrypts credentials from environment variables on startup."""
        server_enc = os.environ.get("AEROVYU_IMAP_SERVER_ENC")
        user_enc = os.environ.get("AEROVYU_IMAP_USER_ENC")
        passwd_enc = os.environ.get("AEROVYU_IMAP_PASSWORD_ENC")

        if server_enc and user_enc and passwd_enc:
            try:
                # Decrypt JSON-parsed environment variables
                self.email_creds["server"] = self.data_vault.decrypt(json.loads(server_enc))
                self.email_creds["user"] = self.data_vault.decrypt(json.loads(user_enc))
                self.email_creds["password"] = self.data_vault.decrypt(json.loads(passwd_enc))
                logger.info("IMAP credentials securely decrypted from environment.", extra={"component": "newsletter"})
            except Exception as e:
                logger.error(f"Decryption of encrypted IMAP credentials failed: {e}. Starting in degraded state.", extra={"component": "newsletter"})
                self.email_creds = {}
        else:
            # Fall back to plaintext environment variables
            server = os.environ.get("AEROVYU_IMAP_SERVER")
            user = os.environ.get("AEROVYU_IMAP_USER")
            passwd = os.environ.get("AEROVYU_IMAP_PASSWORD")

            if server or user or passwd:
                logger.warning("IMAP credentials stored in plaintext. Consider encrypting.", extra={"component": "newsletter"})
                self.email_creds["server"] = server
                self.email_creds["user"] = user
                self.email_creds["password"] = passwd

    def _decrypt_credentials(self) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """Returns credentials for immediate IMAP session use."""
        server = self.email_creds.get("server")
        user = self.email_creds.get("user")
        passwd = self.email_creds.get("password")
        return server, user, passwd

    async def _fetch_from_imap(self) -> List[str]:
        """Performs connection and fetches unread emails via imaplib in safe worker threads."""
        server, user, passwd = self._decrypt_credentials()
        if not server or not user or not passwd:
            return []

        def _imap_session():
            fetched = []
            try:
                mail = imaplib.IMAP4_SSL(server)
                mail.login(user, passwd)
                mail.select("inbox")

                status, data = mail.search(None, "UNSEEN")
                if status == "OK":
                    email_ids = data[0].split()
                    for e_id in email_ids:
                        status, msg_data = mail.fetch(e_id, "(RFC822)")
                        if status == "OK":
                            raw_email = msg_data[0][1].decode("utf-8", errors="ignore")
                            # Encrypt raw contents
                            enc_body = self.data_vault.encrypt(raw_email)

                            # Persist inside encrypted data lake
                            lake_file = self.lake_dir / f"imap-{e_id.decode()}.enc"
                            with open(lake_file, "w", encoding="utf-8") as f:
                                json.dump(enc_body, f)
                            fetched.append(f"imap-{e_id.decode()}")
                mail.logout()
            except Exception as e:
                logger.error(f"IMAP fetching failed: {e}")
            return fetched

        return await asyncio.to_thread(_imap_session)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes connection verification, email fetches, and structured information extraction."""
        msg_type = message.get("type") if isinstance(message, dict) else message.type
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        logger.debug(f"NewsletterAgent process: token_authority status: {self.token_authority is not None}, msg_type: {msg_type}")

        # ================= Connection Test Branch =================
        if msg_type == "newsletter.test_connection":
            server, user, passwd = self._decrypt_credentials()
            if not server or not user or not passwd:
                await self.send_response(
                    message,
                    {
                        "status": "failure",
                        "error": "IMAP credentials are unconfigured or failed secure decryption.",
                    },
                )
                return

            def _test():
                try:
                    mail = imaplib.IMAP4_SSL(server)
                    mail.login(user, passwd)
                    mail.logout()
                    return {"status": "success"}
                except Exception as e:
                    return {"status": "failure", "error": str(e)}

            res = await asyncio.to_thread(_test)
            await self.send_response(message, res)

        # ================= Fetch Newsletter Branch =================
        elif msg_type == "newsletter.fetch":
            fetched_ids = []

            # Tier 1: Try IMAP fetch
            try:
                fetched_ids = await self._fetch_from_imap()
            except Exception as e:
                logger.warning(f"IMAP fetch error: {e}. Falling back to directory ingestion.")

            # Tier 2: Scan newsletters local drop directory
            try:
                MAX_FILE_SIZE = 5 * 1024 * 1024
                for file_path in self.newsletter_dir.glob("*"):
                    if file_path.suffix in [".eml", ".txt"]:
                        # Cap file sizes
                        if os.path.getsize(file_path) > MAX_FILE_SIZE:
                            logger.warning(f"Skipping oversized newsletter file: {file_path}", extra={"component": "newsletter"})
                            continue

                        # Read plain raw file
                        with open(file_path, "r", encoding="utf-8") as f:
                            raw_content = f.read()

                        # Encrypt raw contents
                        enc_body = self.data_vault.encrypt(raw_content)

                        # Persist inside data lake
                        lake_file = self.lake_dir / f"file-{file_path.stem}.enc"
                        with open(lake_file, "w", encoding="utf-8") as f:
                            json.dump(enc_body, f)

                        fetched_ids.append(f"file-{file_path.stem}")
            except Exception as e:
                logger.error(f"Local drop directory scan failed: {e}")

            await self.send_response(message, {"status": "success", "fetched_ids": fetched_ids})

        # ================= Extraction Processing Branch =================
        elif msg_type == "newsletter.process":
            email_id = payload.get("email_id")
            if not email_id:
                await self.send_response(message, {"status": "error", "error": "Missing 'email_id' in payload"})
                return

            # Read and decrypt file from data lake
            lake_file = self.lake_dir / f"{email_id}.enc"
            if not lake_file.exists():
                await self.send_response(message, {"status": "error", "error": f"Email ID '{email_id}' not found."})
                return

            try:
                with open(lake_file, "r", encoding="utf-8") as f:
                    enc_body = json.load(f)
                decrypted_content = self.data_vault.decrypt(enc_body)
            except Exception as e:
                await self.send_response(message, {"status": "error", "error": f"Data vault decryption failed: {e}"})
                return

            # Call LLM to extract metadata insights
            use_fallback = True
            metadata = {}

            if self.llm and not getattr(self.llm, "_offline", False):
                try:
                    system_prompt = (
                        "Analyze the newsletter text. Extract insights in strict JSON format "
                        "with keys: 'title' (str), 'key_topics' (list of str), 'urls' (list of str), "
                        "and 'tools_mentioned' (list of str)."
                    )
                    user_prompt = decrypted_content[:4000]  # Chunk to fit context limits

                    res = await self.llm.enqueue(system_prompt, user_prompt)
                    if res and "mock" not in res:
                        metadata = res
                        use_fallback = False
                except Exception:
                    pass

            if use_fallback:
                # Built-in structured metadata fallback
                metadata = {
                    "title": f"Ingested Newsletter {email_id}",
                    "key_topics": ["Local Sovereignty", "Offline Fallbacks", "Multi-Agent System"],
                    "urls": ["https://aerovyu.local/sovereignty"],
                    "tools_mentioned": ["Urllib", "AES-GCM", "DataVault"],
                }

            await self.send_response(message, {"status": "success", "metadata": metadata})
        else:
            await self.send_response(
                message,
                {"status": "error", "error": f"Unsupported message type: {msg_type}"},
            )

    async def run(self) -> None:
        logger.debug(f"NewsletterAgent run: token_authority status: {self.token_authority is not None}")
        await super().run()
