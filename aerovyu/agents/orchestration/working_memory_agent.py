import time
import json
import os
import uuid
import hashlib
import logging
import asyncio
from typing import Dict, List, Any, Union, Optional
from pathlib import Path

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.orchestration.working_memory_agent")

class WorkingMemoryAgent(BaseAgent):
    """
    Phase 12 – Working Memory Agent
    Capability: orchestrator.memory
    Holds a shared transient scratchpad of session states with TTL, archiving state on expiration.
    """
    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        data_vault: Optional[Any] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        sweep_interval: float = 300.0
    ):
        super().__init__(agent_id, ["orchestrator.memory"], bus, token_authority, wiki_index)
        self.data_vault = data_vault
        self.sweep_interval = sweep_interval
        self.memory: Dict[str, Dict[str, Any]] = {}
        self._sweep_task: Optional[asyncio.Task] = None

    async def run(self) -> None:
        """Starts the main run loop and spawns the background TTL sweep loop."""
        self._sweep_task = asyncio.create_task(self._ttl_sweep_loop())
        try:
            await super().run()
        finally:
            if self._sweep_task:
                self._sweep_task.cancel()

    async def _ttl_sweep_loop(self):
        """Sweeps expired keys every sweep_interval, archives to DatabaseAgent, then purges."""
        while True:
            try:
                await asyncio.sleep(self.sweep_interval)
                now = time.time()
                expired_sessions = []
                
                for session_id, record in list(self.memory.items()):
                    created_at = record["created_at"]
                    ttl = record["ttl"]
                    if now - created_at > ttl:
                        expired_sessions.append(session_id)
                        
                for session_id in expired_sessions:
                    record = self.memory[session_id]
                    # Run archiving as a background non-blocking task
                    asyncio.create_task(self._archive_session(session_id, record))
                    # Purge from memory immediately
                    del self.memory[session_id]
                    logger.info(f"Purged expired session {session_id} from working memory.")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in WorkingMemoryAgent sweep loop: {e}")

    async def _archive_session(self, session_id: str, record: Dict[str, Any]):
        """Serializes and encrypts expired session data, saving metadata via DatabaseAgent."""
        session_data_str = json.dumps(record["data"])
        
        # Encrypt the serialized string
        if self.data_vault:
            enc_payload = self.data_vault.encrypt(session_data_str)
            ciphertext = json.dumps(enc_payload)
        else:
            ciphertext = session_data_str
            
        plaintext_sha256 = hashlib.sha256(session_data_str.encode('utf-8')).hexdigest()
        ciphertext_sha256 = hashlib.sha256(ciphertext.encode('utf-8')).hexdigest()
        
        # Save to data_lake/
        os.makedirs("data_lake", exist_ok=True)
        vault_path = os.path.join("data_lake", f"session_archive_{session_id}_{int(time.time())}.enc")
        with open(vault_path, "w", encoding="utf-8") as f:
            f.write(ciphertext)

        # Call DatabaseAgent via RPC call
        temp_id = f"temp-{self.agent_id}-{uuid.uuid4()}"
        await self.bus.register(temp_id, [])
        token = self.token_authority.create_token(self.agent_id, ["storage.database"], lifespan=60)
        
        store_msg = {
            "sender": temp_id,
            "receiver": "agent-database",
            "correlation_id": str(uuid.uuid4()),
            "token": token,
            "type": "storage.database",
            "payload": {
                "action": "store",
                "correlation_id": f"archive-{session_id}",
                "url": f"session://{session_id}",
                "vault_path": vault_path,
                "plaintext_sha256": plaintext_sha256,
                "ciphertext_sha256": ciphertext_sha256,
                "source": "working_memory",
                "upload_session_id": session_id
            }
        }
        try:
            await self.bus.send_message("agent-database", store_msg)
            # Wait brief moment for DB response (non-blocking for fire-and-forget in background thread)
            queue = await self.bus.get_queue(temp_id)
            await asyncio.wait_for(queue.get(), timeout=3.0)
        except Exception as e:
            logger.error(f"Failed to record session archive inside database: {e}")
        finally:
            await self.bus.unregister(temp_id)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload", {}) if isinstance(message, dict) else message.payload
        if not payload:
            await self.send_response(message, {"status": "error", "error": "Missing payload."})
            return
            
        action = payload.get("action", "")
        session_id = payload.get("session_id")
        
        if not session_id:
            await self.send_response(message, {"status": "error", "error": "Missing 'session_id' in payload."})
            return

        if action == "write":
            data = payload.get("data", {})
            ttl = payload.get("ttl", 3600)
            
            if session_id not in self.memory:
                self.memory[session_id] = {
                    "data": {},
                    "created_at": time.time(),
                    "ttl": ttl
                }
            self.memory[session_id]["data"].update(data)
            self.memory[session_id]["created_at"] = time.time()  # reset activity TTL timestamp
            self.memory[session_id]["ttl"] = ttl
            
            await self.send_response(message, {"status": "written"})

        elif action == "read":
            record = self.memory.get(session_id)
            if record:
                # Reset TTL on read to sustain session activity
                record["created_at"] = time.time()
                await self.send_response(message, {"status": "success", "data": record["data"]})
            else:
                await self.send_response(message, {"status": "success", "data": {}})

        elif action == "clear":
            if session_id in self.memory:
                del self.memory[session_id]
            await self.send_response(message, {"status": "cleared"})
            
        else:
            await self.send_response(message, {"status": "error", "error": f"Unknown action: {action}"})
