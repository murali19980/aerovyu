import asyncio
import tempfile
import unittest
from pathlib import Path
from aerovyu.core.exceptions import (
    BusRoutingError,
    TokenExpired,
    InvalidToken,
    AgentNotFound,
)
from aerovyu.core.schema import Message
from aerovyu.core.encryption import DataVault
from aerovyu.core.security import TokenAuthority
from aerovyu.core.bus import MessageBus


class TestMessageSchema(unittest.TestCase):
    def test_valid_message(self):
        msg = Message(
            sender="agentA",
            receiver="agentB",
            correlation_id="uuid123",
            token="token123",
            type="event.test",
            payload={"key": "value"},
        )
        # Should validate without raising errors
        msg.validate()
        d = msg.to_dict()
        self.assertEqual(d["sender"], "agentA")

        msg_from = Message.from_dict(d)
        self.assertEqual(msg_from.correlation_id, "uuid123")

    def test_invalid_message_types(self):
        msg = Message(
            sender="",
            receiver="agentB",
            correlation_id="uuid123",
            token="token123",
            type="event.test",
            payload={},
        )
        with self.assertRaises(ValueError):
            msg.validate()


class TestDataVault(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.key_path = Path(self.temp_dir.name) / "vault.key"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_encrypt_decrypt(self):
        vault = DataVault(self.key_path)
        secret_text = "Highly Sensitive Data"

        encrypted = vault.encrypt(secret_text)
        self.assertIn("ciphertext", encrypted)
        self.assertIn("nonce", encrypted)

        decrypted = vault.decrypt(encrypted)
        self.assertEqual(decrypted, secret_text)

    def test_vault_key_persistence(self):
        # Generate key in first vault
        vault1 = DataVault(self.key_path)
        encrypted1 = vault1.encrypt("Secret")

        # Load key in second vault using same file
        vault2 = DataVault(self.key_path)
        decrypted = vault2.decrypt(encrypted1)
        self.assertEqual(decrypted, "Secret")


class TestTokenAuthority(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        temp_path = Path(self.temp_dir.name)
        self.private_key_path = temp_path / "private.pem"
        self.public_key_path = temp_path / "public.pem"
        self.authority = TokenAuthority(self.private_key_path, self.public_key_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_token_creation_and_verification(self):
        capabilities = ["read.data", "write.data"]
        token = self.authority.create_token(
            session_id="agent-xyz", capabilities=capabilities, lifespan=100
        )

        # Successful verification
        payload = self.authority.verify_token(token, "read.data")
        self.assertEqual(payload["sub"], "agent-xyz")
        self.assertListEqual(payload["capabilities"], capabilities)

        # Failed verification (missing capability)
        with self.assertRaises(InvalidToken):
            self.authority.verify_token(token, "admin.super")

    def test_token_expiration(self):
        # Create token with lifespan = -10 seconds
        token = self.authority.create_token(
            session_id="expired-agent", capabilities=["read"], lifespan=-10
        )
        with self.assertRaises(TokenExpired):
            self.authority.verify_token(token, "read")

    def test_request_elevation(self):
        # Requester has auditor capability
        auditor_token = self.authority.create_token(
            session_id="auditor-agent", capabilities=["compliance.audit"], lifespan=60
        )

        # Request elevation to super privilege
        elevated_token = self.authority.request_elevation(
            requester_token=auditor_token,
            requested_capabilities=["super.privilege"],
            lifespan=10,
        )

        # Verify elevated capability works
        payload = self.authority.verify_token(elevated_token, "super.privilege")
        self.assertEqual(payload["sub"], "auditor-agent")


class TestMessageBus(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bus = MessageBus(queue_size=5)

    async def test_agent_registration_and_discovery(self):
        await self.bus.register("agent-1", ["process.data"])
        await self.bus.register("agent-2", ["process.data", "export.report"])

        agents = await self.bus.discover("process.data")
        self.assertEqual(set(agents), {"agent-1", "agent-2"})

        agents_export = await self.bus.discover("export.report")
        self.assertEqual(agents_export, ["agent-2"])

        await self.bus.unregister("agent-2")
        agents_after = await self.bus.discover("process.data")
        self.assertEqual(agents_after, ["agent-1"])

    async def test_message_send_and_receive(self):
        agent_id = "test-agent"
        await self.bus.register(agent_id, ["capability"])

        msg = Message(
            sender=agent_id,
            receiver=agent_id,
            correlation_id="corr-1",
            token="token1",
            type="event",
            payload={"ok": True},
        )

        await self.bus.send_message(agent_id, msg)

        queue = await self.bus.get_queue(agent_id)
        received = await asyncio.wait_for(queue.get(), timeout=3.0)

        self.assertEqual(received.correlation_id, "corr-1")
        self.assertEqual(received.payload["ok"], True)

    async def test_send_to_unregistered_agent(self):
        msg = Message(
            sender="agent-1",
            receiver="non-existent",
            correlation_id="corr-2",
            token="token1",
            type="event",
            payload={},
        )
        with self.assertRaises(AgentNotFound):
            await self.bus.send_message("non-existent", msg)


if __name__ == "__main__":
    unittest.main()
