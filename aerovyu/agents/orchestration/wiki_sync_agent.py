import time
import json
import os
import uuid
import hashlib
import sqlite3
import logging
import asyncio
from typing import Dict, List, Any, Union, Optional
from pathlib import Path

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message
from aerovyu.core.wiki_helper import parse_all_wikis
from aerovyu.core.config_loader import PROJECT_ROOT

logger = logging.getLogger("aerovyu.agents.orchestration.wiki_sync_agent")

class WikiSyncAgent(BaseAgent):
    """
    Phase 12 – Wiki Sync Agent
    Capability: orchestrator.wiki_sync
    Background task that parses agent wikis, tracks new entries, and publishes proactive cross-agent alerts.
    """
    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        db_path: str = "data/wiki_sync.db",
        sync_interval: float = 3600.0
    ):
        super().__init__(agent_id, ["orchestrator.wiki_sync"], bus, token_authority, wiki_index)
        self.db_path = db_path
        self.sync_interval = sync_interval
        self._sync_task: Optional[asyncio.Task] = None
        self._init_db()

    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS processed_wikis (
                    entry_hash TEXT PRIMARY KEY,
                    processed_at REAL
                )
            """)
            conn.commit()
        finally:
            conn.close()

    async def run(self) -> None:
        """Starts queue loop and spawns the background wiki parsing task."""
        self._sync_task = asyncio.create_task(self._wiki_sync_loop())
        try:
            await super().run()
        finally:
            if self._sync_task:
                self._sync_task.cancel()

    async def _wiki_sync_loop(self):
        """Periodically scans agent wiki markdown files for new insights to propagate."""
        while True:
            try:
                await asyncio.sleep(self.sync_interval)
                await self.sync_now()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in WikiSyncAgent sync loop: {e}")

    async def sync_now(self):
        """Scans all wikis and publishes insights immediately."""
        wiki_root = PROJECT_ROOT / "wiki"
        if not wiki_root.exists():
            return

        # Find all agent directories
        agent_ids = [d.name for d in wiki_root.iterdir() if d.is_dir()]
        if not agent_ids:
            return

        aggregated_entries = parse_all_wikis(agent_ids)
        conn = sqlite3.connect(self.db_path)
        
        try:
            for error_type, entries in aggregated_entries.items():
                for entry in entries:
                    # Construct a unique hash for each entry
                    entry_str = (
                        f"{entry.get('agent_id')}:"
                        f"{entry.get('correlation_id')}:"
                        f"{entry.get('error_type')}:"
                        f"{entry.get('context')}:"
                        f"{entry.get('resolution')}"
                    )
                    entry_hash = hashlib.sha256(entry_str.encode('utf-8')).hexdigest()

                    # Check if hash is already processed
                    cursor = conn.execute("SELECT 1 FROM processed_wikis WHERE entry_hash = ?", (entry_hash,))
                    if cursor.fetchone() is not None:
                        continue

                    # Process new entry
                    related_agents = entry.get("related_agents", [])
                    if related_agents:
                        # Mark as processed in database
                        conn.execute("INSERT INTO processed_wikis (entry_hash, processed_at) VALUES (?, ?)", (entry_hash, time.time()))
                        conn.commit()

                        # Propagate insight to related agents
                        for rel_agent in related_agents:
                            await self._publish_insight(rel_agent, entry)
        finally:
            conn.close()

    async def _publish_insight(self, target_agent: str, entry: Dict[str, Any]):
        """Mints token and sends a wiki.insight message to a related agent."""
        token = self.token_authority.create_token(self.agent_id, ["wiki.insight"], lifespan=60)
        msg = {
            "sender": self.agent_id,
            "receiver": target_agent,
            "correlation_id": entry.get("correlation_id", str(uuid.uuid4())),
            "token": token,
            "type": "wiki.insight",
            "payload": {
                "insight": entry.get("resolution"),
                "error_type": entry.get("error_type"),
                "context": entry.get("context")
            }
        }
        try:
            await self.bus.send_message(target_agent, msg)
            logger.info(f"WikiSyncAgent proactive insight dispatched to related agent {target_agent}.")
        except Exception as e:
            logger.error(f"Failed to publish wiki insight to {target_agent}: {e}")

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes manual trigger commands."""
        payload = message.get("payload", {}) if isinstance(message, dict) else message.payload
        action = payload.get("action", "")
        if action == "sync":
            await self.sync_now()
            await self.send_response(message, {"status": "success", "message": "Manual sync completed."})
        else:
            await self.send_response(message, {"status": "error", "error": f"Unknown action: {action}"})
