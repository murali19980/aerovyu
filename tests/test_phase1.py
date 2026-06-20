import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from typing import Dict, Any, Union

from aerovyu.core.circuit_breaker import CircuitBreaker
from aerovyu.core.wiki_helper import append_wiki_entry, parse_all_wikis
from aerovyu.core.file_lock import acquire_lock, release_lock
from aerovyu.core.ollama_worker import OllamaWorker
from aerovyu.core.model_router import ModelRouter
from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message
from aerovyu.core.exceptions import InvalidToken


class MockOllamaWorker(OllamaWorker):
    """Mocks standard OllamaWorker behavior returning canned responses."""

    def __init__(self, canned_response: Dict[str, Any]):
        super().__init__()
        self.canned_response = canned_response

    async def enqueue(self, system_prompt: str, user_prompt: str, timeout: float = 30.0) -> Dict[str, Any]:
        return self.canned_response


class ConcreteAgent(BaseAgent):
    """A concrete implementation of BaseAgent for testing."""

    async def process(self, message: Union[Message, dict]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        if payload and payload.get("trigger_error"):
            raise RuntimeError("Test processing failure")
        await self.send_response(message, {"echo": payload})


class TestCircuitBreaker(unittest.TestCase):
    def test_initial_state_closed(self):
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout=0.5)
        self.assertEqual(cb.state, "CLOSED")
        self.assertTrue(cb.allow_request())

    def test_trip_to_open(self):
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout=0.5)
        cb.record_failure()
        self.assertEqual(cb.state, "CLOSED")
        self.assertTrue(cb.allow_request())

        cb.record_failure()
        self.assertEqual(cb.state, "OPEN")
        self.assertFalse(cb.allow_request())

    def test_half_open_after_timeout(self):
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout=0.1)
        cb.record_failure()
        cb.record_failure()
        self.assertEqual(cb.state, "OPEN")

        # Wait for timeout to expire
        time.sleep(0.15)
        self.assertTrue(cb.allow_request())
        self.assertEqual(cb.state, "HALF_OPEN")

    def test_reset_after_success(self):
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout=0.1)
        cb.record_failure()
        cb.record_failure()
        self.assertEqual(cb.state, "OPEN")

        time.sleep(0.15)
        cb.allow_request()  # transitions to HALF_OPEN
        self.assertEqual(cb.state, "HALF_OPEN")

        cb.record_success()
        self.assertEqual(cb.state, "CLOSED")
        self.assertEqual(cb.failure_count, 0)


class TestWikiHelper(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        # Set config/PROJECT_ROOT or hijack via monkeypatch
        import aerovyu.core.wiki_helper as wh
        self.original_project_root = wh.PROJECT_ROOT
        wh.PROJECT_ROOT = Path(self.temp_dir.name)

    def tearDown(self):
        import aerovyu.core.wiki_helper as wh
        wh.PROJECT_ROOT = self.original_project_root
        self.temp_dir.cleanup()

    def test_append_and_parse(self):
        agent_id = "agent-wiki-test"
        entry1 = {
            "correlation_id": "corr-p1-1",
            "timestamp": "2026-05-24T12:00:00Z",
            "error_type": "ValueError",
            "context": "Invalid inputs provided",
            "resolution": "Check payload validation schema",
            "validation": "Approved",
        }
        entry2 = {
            "correlation_id": "corr-p1-2",
            "timestamp": "2026-05-24T12:05:00Z",
            "error_type": "ValueError",
            "context": "Connection timed out",
            "resolution": "Retry request with exponential backoff",
        }

        append_wiki_entry(agent_id, entry1)
        append_wiki_entry(agent_id, entry2)

        # Parse wikis
        parsed = parse_all_wikis([agent_id])
        self.assertIn("valueerror", parsed)
        entries = parsed["valueerror"]
        self.assertEqual(len(entries), 2)

        self.assertEqual(entries[0]["correlation_id"], "corr-p1-1")
        self.assertEqual(entries[0]["context"], "Invalid inputs provided")
        self.assertEqual(entries[0]["resolution"], "Check payload validation schema")
        self.assertEqual(entries[0]["validation"], "Approved")

        self.assertEqual(entries[1]["correlation_id"], "corr-p1-2")
        self.assertEqual(entries[1]["resolution"], "Retry request with exponential backoff")
        self.assertEqual(entries[1]["validation"], "Pending manual intervention")

    def test_parse_empty(self):
        parsed = parse_all_wikis(["non-existent-agent"])
        self.assertEqual(parsed, {})


class TestFileLock(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.target_file = str(Path(self.temp_dir.name) / "test.txt")

    def tearDown(self):
        self.temp_dir.cleanup()

    async def test_acquire_release(self):
        acquired = await acquire_lock(self.target_file)
        self.assertTrue(acquired)
        self.assertTrue(os.path.exists(self.target_file + ".lock"))

        # Try acquiring again while locked
        re_acquire = await acquire_lock(self.target_file)
        self.assertFalse(re_acquire)

        # Release and acquire again
        release_lock(self.target_file)
        self.assertFalse(os.path.exists(self.target_file + ".lock"))

        re_acquire2 = await acquire_lock(self.target_file)
        self.assertTrue(re_acquire2)
        release_lock(self.target_file)

    async def test_concurrent_acquire(self):
        # Fire multiple concurrent acquisition calls
        results = await asyncio.gather(
            acquire_lock(self.target_file),
            acquire_lock(self.target_file),
            acquire_lock(self.target_file),
        )
        # Exactly one must succeed, others fail
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 2)
        release_lock(self.target_file)


class TestModelRouter(unittest.IsolatedAsyncioTestCase):
    async def test_route_with_mock_worker(self):
        canned = {"answer": "Routed successfully!"}
        mock_worker = MockOllamaWorker(canned)
        router = ModelRouter(mock_worker)

        result = await router.route(
            system_prompt="sys",
            user_prompt="user",
            task_type="code",
            timeout=2.0,
        )
        self.assertEqual(result, canned)
        self.assertEqual(mock_worker._model_name, "llama3")  # restored back to default default_model_name


class TestBaseAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.keys_path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.token_authority = TokenAuthority(
            self.keys_path / "private.pem",
            self.keys_path / "public.pem",
        )

        self.agent_id = "test-concrete-agent"
        self.capabilities = ["test.action"]
        self.cb = CircuitBreaker(failure_threshold=2, recovery_timeout=1.0)

        # Pre-populate some wiki entries for self-healing tests
        self.wiki_index = {
            "runtimeerror": [
                {
                    "timestamp": "2026-05-24T10:00:00Z",
                    "resolution": "Check parameters validity and retry.",
                }
            ]
        }

        self.agent = ConcreteAgent(
            agent_id=self.agent_id,
            capabilities=self.capabilities,
            bus=self.bus,
            token_authority=self.token_authority,
            wiki_index=self.wiki_index,
            circuit_breaker=self.cb,
        )
        self.agent_task = asyncio.create_task(self.agent.run())

    async def asyncTearDown(self):
        self.agent_task.cancel()
        await asyncio.gather(self.agent_task, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_successful_message(self):
        sender_id = "supervisor-test"
        await self.bus.register(sender_id, ["auditor"])

        token = self.token_authority.create_token(
            session_id=sender_id,
            capabilities=["test.action"],
            lifespan=60,
        )

        msg = {
            "sender": sender_id,
            "receiver": self.agent_id,
            "correlation_id": "test-c1",
            "token": token,
            "type": "test.action",
            "payload": {"value": 42},
        }

        # Route the message
        await self.bus.send_message(self.agent_id, msg)

        # Wait for agent response in sender queue
        sender_queue = await self.bus.get_queue(sender_id)
        resp_envelope = await asyncio.wait_for(sender_queue.get(), timeout=3.0)

        self.assertEqual(resp_envelope.correlation_id, "test-c1")
        self.assertEqual(resp_envelope.payload["echo"]["value"], 42)

    async def test_token_verification_failure(self):
        sender_id = "supervisor-test"
        await self.bus.register(sender_id, ["auditor"])

        # Invalid token (forged key or unsigned string)
        invalid_token = "invalid-jwt-token"

        msg = {
            "sender": sender_id,
            "receiver": self.agent_id,
            "correlation_id": "test-c2",
            "token": invalid_token,
            "type": "test.action",
            "payload": {"value": 42},
        }

        await self.bus.send_message(self.agent_id, msg)

        sender_queue = await self.bus.get_queue(sender_id)
        resp_envelope = await asyncio.wait_for(sender_queue.get(), timeout=3.0)

        self.assertEqual(resp_envelope.correlation_id, "test-c2")
        self.assertIn("error", resp_envelope.payload)

    async def test_circuit_breaker_trip(self):
        sender_id = "supervisor-test"
        await self.bus.register(sender_id, ["auditor"])

        token = self.token_authority.create_token(
            session_id=sender_id,
            capabilities=["test.action"],
            lifespan=60,
        )

        # Trigger first failure
        msg1 = {
            "sender": sender_id,
            "receiver": self.agent_id,
            "correlation_id": "fail-1",
            "token": token,
            "type": "test.action",
            "payload": {"trigger_error": True},
        }
        await self.bus.send_message(self.agent_id, msg1)
        sender_queue = await self.bus.get_queue(sender_id)
        resp1 = await asyncio.wait_for(sender_queue.get(), timeout=3.0)
        self.assertIn("Agent error", resp1.payload["error"])
        # Check self-healing wiki suggestion
        self.assertEqual(resp1.payload["wiki_suggestion"], "Check parameters validity and retry.")
        self.assertEqual(self.cb.state, "CLOSED")

        # Trigger second failure to trip circuit breaker
        msg2 = {
            "sender": sender_id,
            "receiver": self.agent_id,
            "correlation_id": "fail-2",
            "token": token,
            "type": "test.action",
            "payload": {"trigger_error": True},
        }
        await self.bus.send_message(self.agent_id, msg2)
        resp2 = await asyncio.wait_for(sender_queue.get(), timeout=3.0)
        self.assertEqual(self.cb.state, "OPEN")

        # Trigger third request which gets immediately blocked by circuit breaker
        msg3 = {
            "sender": sender_id,
            "receiver": self.agent_id,
            "correlation_id": "fail-3",
            "token": token,
            "type": "test.action",
            "payload": {"value": 10},
        }
        await self.bus.send_message(self.agent_id, msg3)
        resp3 = await asyncio.wait_for(sender_queue.get(), timeout=3.0)
        self.assertIn("Circuit breaker is OPEN", resp3.payload["error"])


if __name__ == "__main__":
    unittest.main()
