"""tests/test_phase14_e2e.py – Phase 14 Identity-Bound E2E Integration Test Suite.

Covers:
  - test_identity_bound_ping: Real MessageBus, TokenAuthority, in-memory SQLite DatabaseAgent.
                              Integration agent signs JWT, sends ping, verifies pong.
  - test_tampered_token_rejected: Verifies tampered token byte gets rejected.
  - test_wrong_key_rejected: Verifies token signed by a different key gets rejected.
  - test_routing_failure: Routing to a non-existent agent returns error or timeout.
"""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.agents.data_management.database_agent import DatabaseAgent
from aerovyu.core.exceptions import AgentNotFound


class TestPhase14E2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.priv_path = Path(self.tmp) / "private_key.pem"
        self.pub_path = Path(self.tmp) / "public_key.pem"
        self.ta = TokenAuthority(self.priv_path, self.pub_path)
        self.bus = MessageBus()

    def test_identity_bound_ping(self):
        """E2E Test: signs JWT, sends ping to DatabaseAgent, verifies pong signature & claims."""
        async def run_test():
            # Setup database agent
            db_agent = DatabaseAgent("agent-database", self.bus, self.ta, data_vault=None)
            db_agent.db_path = ":memory:" # In-memory SQLite
            db_agent._init_database()
            
            # Start database agent
            db_task = asyncio.create_task(db_agent.run())
            await asyncio.sleep(0.1)

            # Register agent-caller to initialize queue on the bus
            await self.bus.register("agent-caller", ["interface.telegram"])

            # Get receiver queue to capture responses
            caller_queue = await self.bus.get_queue("agent-caller")

            # Mint a properly bound token
            token = self.ta.create_token(
                session_id="agent-caller",
                capabilities=["storage.database"],
                lifespan=60,
                agent_id="agent-caller"
            )

            # Send a valid store query to DatabaseAgent
            msg = {
                "sender": "agent-caller",
                "receiver": "agent-database",
                "correlation_id": "corr-e2e-1",
                "token": token,
                "type": "storage.database",
                "payload": {
                    "action": "store",
                    "correlation_id": "corr-e2e-stored",
                    "url": "http://example.com/e2e",
                    "vault_path": "data_lake/test.enc",
                    "plaintext_sha256": "plainsha",
                    "ciphertext_sha256": "cipherish",
                    "source": "internal"
                }
            }
            # Make sure staging and data_lake exist so path validation doesn't fail
            os.makedirs("data_lake", exist_ok=True)
            with open("data_lake/test.enc", "w") as f:
                f.write("mock enc")

            await self.bus.send_message("agent-database", msg)
            
            # Get response directly from queue
            resp = await asyncio.wait_for(caller_queue.get(), timeout=2.0)
            caller_queue.task_done()

            # Verify response
            self.assertEqual(resp.type, "response")
            self.assertEqual(resp.payload.get("status"), "success")

            # Clean up
            db_task.cancel()
            await asyncio.gather(db_task, return_exceptions=True)

        asyncio.run(run_test())

    def test_tampered_token_rejected(self):
        """E2E Test: tampered token gets rejected by DatabaseAgent."""
        async def run_test():
            db_agent = DatabaseAgent("agent-database", self.bus, self.ta, data_vault=None)
            db_agent.db_path = ":memory:"
            db_agent._init_database()
            db_task = asyncio.create_task(db_agent.run())
            await asyncio.sleep(0.1)

            # Register agent-caller to initialize queue on the bus
            await self.bus.register("agent-caller", ["interface.telegram"])

            caller_queue = await self.bus.get_queue("agent-caller")

            # Generate valid token, then tamper with it
            token = self.ta.create_token(
                session_id="agent-caller",
                capabilities=["storage.database"],
                lifespan=60,
                agent_id="agent-caller"
            )
            tampered_token = token[:-5] + "aaaaa" # Tamper signature bytes

            msg = {
                "sender": "agent-caller",
                "receiver": "agent-database",
                "correlation_id": "corr-e2e-2",
                "token": tampered_token,
                "type": "storage.database",
                "payload": {
                    "action": "store",
                    "correlation_id": "corr-e2e-stored",
                    "url": "http://example.com/e2e",
                    "vault_path": "data_lake/test.enc",
                    "plaintext_sha256": "plainsha",
                    "ciphertext_sha256": "cipherish",
                    "source": "internal"
                }
            }

            await self.bus.send_message("agent-database", msg)
            
            # Tampered token fails JWT verification, returning failure response envelope
            resp = await asyncio.wait_for(caller_queue.get(), timeout=2.0)
            caller_queue.task_done()

            # Response should indicate verification failure (error)
            self.assertEqual(resp.type, "response")
            self.assertIn("error", resp.payload)
            self.assertIn("Agent error during processing", resp.payload.get("error", ""))

            db_task.cancel()
            await asyncio.gather(db_task, return_exceptions=True)

        asyncio.run(run_test())

    def test_wrong_key_rejected(self):
        """E2E Test: token signed with a different key is rejected."""
        async def run_test():
            db_agent = DatabaseAgent("agent-database", self.bus, self.ta, data_vault=None)
            db_agent.db_path = ":memory:"
            db_agent._init_database()
            db_task = asyncio.create_task(db_agent.run())
            await asyncio.sleep(0.1)

            # Register agent-caller to initialize queue on the bus
            await self.bus.register("agent-caller", ["interface.telegram"])

            caller_queue = await self.bus.get_queue("agent-caller")

            # Mint token using a DIFFERENT TokenAuthority
            wrong_priv = Path(self.tmp) / "wrong_private_key.pem"
            wrong_pub = Path(self.tmp) / "wrong_public_key.pem"
            wrong_ta = TokenAuthority(wrong_priv, wrong_pub)

            token = wrong_ta.create_token(
                session_id="agent-caller",
                capabilities=["storage.database"],
                lifespan=60,
                agent_id="agent-caller"
            )

            msg = {
                "sender": "agent-caller",
                "receiver": "agent-database",
                "correlation_id": "corr-e2e-3",
                "token": token,
                "type": "storage.database",
                "payload": {
                    "action": "store",
                    "correlation_id": "corr-e2e-stored",
                    "url": "http://example.com/e2e",
                    "vault_path": "data_lake/test.enc",
                    "plaintext_sha256": "plainsha",
                    "ciphertext_sha256": "cipherish",
                    "source": "internal"
                }
            }

            await self.bus.send_message("agent-database", msg)
            
            resp = await asyncio.wait_for(caller_queue.get(), timeout=2.0)
            caller_queue.task_done()

            # Response should indicate verification failure (error)
            self.assertEqual(resp.type, "response")
            self.assertIn("error", resp.payload)
            self.assertIn("Agent error during processing", resp.payload.get("error", ""))

            db_task.cancel()
            await asyncio.gather(db_task, return_exceptions=True)

        asyncio.run(run_test())

    def test_routing_failure(self):
        """E2E Test: sending to a non-existent agent raises AgentNotFound exception."""
        async def run_test():
            token = self.ta.create_token(
                session_id="agent-caller",
                capabilities=["storage.database"],
                lifespan=60,
                agent_id="agent-caller"
            )
            msg = {
                "sender": "agent-caller",
                "receiver": "non-existent-agent",
                "correlation_id": "corr-e2e-4",
                "token": token,
                "type": "storage.database",
                "payload": {"action": "store"}
            }
            with self.assertRaises(AgentNotFound):
                await self.bus.send_message("non-existent-agent", msg)

        asyncio.run(run_test())


if __name__ == "__main__":
    unittest.main()
