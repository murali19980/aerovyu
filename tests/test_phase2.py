import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Any, Union

from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core.encryption import DataVault
from aerovyu.core.schema import Message
from aerovyu.agents.orchestration.supervisor import SupervisorAgent
from aerovyu.agents.orchestration.task_fragmenter import TaskFragmenterAgent
from aerovyu.agents.orchestration.context_aggregator import ContextAggregatorAgent
from aerovyu.agents.orchestration.confidence_agent import ConfidenceAgent
from aerovyu.agents.orchestration.scheduler import SchedulerAgent
from aerovyu.agents.orchestration.kernel_auditor import KernelAuditorAgent
from aerovyu.agents.orchestration.benchmark_agent import BenchmarkAgent
from aerovyu.agents.base import BaseAgent


class SimpleEchoAgent(BaseAgent):
    """Simple concrete echo agent used for integration testing."""

    def __init__(self, agent_id, bus, token_authority):
        super().__init__(agent_id, ["demo.test"], bus, token_authority)

    async def process(self, message: Union[Message, dict]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        await self.send_response(message, {"status": "success", "echo": payload.get("echo")})


class TestSupervisor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        keys_path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.token_authority = TokenAuthority(
            keys_path / "private.pem",
            keys_path / "public.pem",
        )
        self.data_vault = DataVault(keys_path / "vault.key")
        self.supervisor = SupervisorAgent("agent-supervisor", self.bus, self.token_authority, self.data_vault)
        self.supervisor_task = asyncio.create_task(self.supervisor.run())

        # Register demo client
        self.client_id = "supervisor-orchestrator"
        await self.bus.register(self.client_id, ["orchestrator.supervisor"])
        self.client_queue = await self.bus.get_queue(self.client_id)

    async def asyncTearDown(self):
        self.supervisor_task.cancel()
        await asyncio.gather(self.supervisor_task, return_exceptions=True)
        self.temp_dir.cleanup()

    def test_plan_test_echo(self):
        plan, caps = self.supervisor._build_plan("TEST_ECHO")
        self.assertIsNotNone(plan)
        self.assertEqual(plan[0]["agent_id"], "agent-demo")
        self.assertEqual(plan[0]["type"], "demo.test")
        self.assertListEqual(caps, ["demo.test"])

    def test_plan_unknown_goal(self):
        plan, caps = self.supervisor._build_plan("UNKNOWN_GOAL")
        self.assertIsNone(plan)
        self.assertEqual(caps, [])

    async def test_execution_with_mock_bus(self):
        # Register a simple echo target agent expected by the plan
        target_agent = SimpleEchoAgent("agent-demo", self.bus, self.token_authority)
        target_task = asyncio.create_task(target_agent.run())

        # Wait for registration tick
        await asyncio.sleep(0.15)

        # Trigger plan execution
        token = self.token_authority.create_token(self.client_id, ["orchestrator.supervisor"])
        goal_msg = {
            "sender": self.client_id,
            "receiver": "agent-supervisor",
            "correlation_id": "goal-c-1",
            "token": token,
            "type": "orchestrator.supervisor",
            "payload": {"goal": "TEST_ECHO"},
        }

        await self.bus.send_message("agent-supervisor", goal_msg)

        # Read supervisor aggregated response
        resp = await asyncio.wait_for(self.client_queue.get(), timeout=5.0)
        self.client_queue.task_done()

        # Decrypt report summary
        enc_report = resp.payload["encrypted_report"]
        decrypted_str = self.data_vault.decrypt(enc_report)
        decrypted_json = json = __import__("json").loads(decrypted_str)

        self.assertEqual(len(decrypted_json), 1)
        self.assertEqual(decrypted_json[0]["result"]["echo"], "Hello from Supervisor")

        # Clean up target task
        target_task.cancel()
        await asyncio.gather(target_task, return_exceptions=True)


class TestTaskFragmenter(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        keys_path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.token_authority = TokenAuthority(
            keys_path / "private.pem",
            keys_path / "public.pem",
        )
        self.agent = TaskFragmenterAgent("agent-task-fragmenter", self.bus, self.token_authority)
        self.task = asyncio.create_task(self.agent.run())

        self.client_id = "supervisor-orchestrator"
        await self.bus.register(self.client_id, ["orchestrator.fragment"])
        self.client_queue = await self.bus.get_queue(self.client_id)

    async def asyncTearDown(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_deterministic_split(self):
        token = self.token_authority.create_token(self.client_id, ["orchestrator.fragment"])
        await asyncio.sleep(0.15)

        # 1. Scrape keyword check
        msg1 = {
            "sender": self.client_id,
            "receiver": "agent-task-fragmenter",
            "correlation_id": "f-1",
            "token": token,
            "type": "orchestrator.fragment",
            "payload": {"task": "Scrape Google News data"},
        }
        await self.bus.send_message("agent-task-fragmenter", msg1)
        resp1 = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()
        sub_tasks = resp1.payload["sub_tasks"]
        self.assertEqual(len(sub_tasks), 2)
        self.assertEqual(sub_tasks[0]["type"], "data.scrape")

        # 2. Default keyword check
        msg2 = {
            "sender": self.client_id,
            "receiver": "agent-task-fragmenter",
            "correlation_id": "f-2",
            "token": token,
            "type": "orchestrator.fragment",
            "payload": {"task": "Build report summary"},
        }
        await self.bus.send_message("agent-task-fragmenter", msg2)
        resp2 = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()
        sub_tasks2 = resp2.payload["sub_tasks"]
        self.assertEqual(sub_tasks2[0]["type"], "demo.test")


class TestContextAggregator(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        keys_path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.token_authority = TokenAuthority(
            keys_path / "private.pem",
            keys_path / "public.pem",
        )
        self.agent = ContextAggregatorAgent("agent-aggregator", self.bus, self.token_authority)
        self.task = asyncio.create_task(self.agent.run())

        self.client_id = "supervisor-orchestrator"
        await self.bus.register(self.client_id, ["orchestrator.aggregate"])
        self.client_queue = await self.bus.get_queue(self.client_id)

    async def asyncTearDown(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_aggregation_and_noise_filtering(self):
        token = self.token_authority.create_token(self.client_id, ["orchestrator.aggregate"])
        await asyncio.sleep(0.15)

        msg = {
            "sender": self.client_id,
            "receiver": "agent-aggregator",
            "correlation_id": "a-1",
            "token": token,
            "type": "orchestrator.aggregate",
            "payload": {
                "results": [
                    {"status": "success", "content": "Sentence A"},
                    {"status": "error", "error": "Connection Timeout occurred"},  # Noise to filter
                    {"status": "success", "content": "Sentence B"},
                ]
            },
        }

        await self.bus.send_message("agent-aggregator", msg)
        resp = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()

        agg = resp.payload["aggregated_result"]
        self.assertEqual(agg, "Sentence A | Sentence B")


class TestConfidenceAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        keys_path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.token_authority = TokenAuthority(
            keys_path / "private.pem",
            keys_path / "public.pem",
        )
        self.agent = ConfidenceAgent("agent-confidence", self.bus, self.token_authority)
        self.agent.decay_interval = 0.05  # Lightning fast decay for testing!
        self.task = asyncio.create_task(self.agent.run())

        self.client_id = "supervisor-orchestrator"
        await self.bus.register(self.client_id, ["orchestrator.confidence"])
        self.client_queue = await self.bus.get_queue(self.client_id)

    async def asyncTearDown(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_update_and_query(self):
        token = self.token_authority.create_token(self.client_id, ["confidence.update", "confidence.query"])
        await asyncio.sleep(0.15)

        # 1. Update score
        msg_up = {
            "sender": self.client_id,
            "receiver": "agent-confidence",
            "correlation_id": "c-up",
            "token": token,
            "type": "confidence.update",
            "payload": {"agent_id": "test-sub", "score": 0.8},
        }
        await self.bus.send_message("agent-confidence", msg_up)
        resp_up = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()
        self.assertEqual(resp_up.payload["status"], "updated")

        # 2. Query score
        msg_q = {
            "sender": self.client_id,
            "receiver": "agent-confidence",
            "correlation_id": "c-q",
            "token": token,
            "type": "confidence.query",
            "payload": {"agent_id": "test-sub"},
        }
        await self.bus.send_message("agent-confidence", msg_q)
        resp_q = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()
        self.assertEqual(resp_q.payload["score"], 0.8)

    async def test_decay(self):
        token = self.token_authority.create_token(self.client_id, ["confidence.update", "confidence.query"])
        await asyncio.sleep(0.15)

        # Set initial score to 0.6
        msg_up = {
            "sender": self.client_id,
            "receiver": "agent-confidence",
            "correlation_id": "c-up",
            "token": token,
            "type": "confidence.update",
            "payload": {"agent_id": "test-sub", "score": 0.6},
        }
        await self.bus.send_message("agent-confidence", msg_up)
        await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()

        # Wait for score decay ticks (moving toward 0.5)
        await asyncio.sleep(0.3)

        # Query score again
        msg_q = {
            "sender": self.client_id,
            "receiver": "agent-confidence",
            "correlation_id": "c-q",
            "token": token,
            "type": "confidence.query",
            "payload": {"agent_id": "test-sub"},
        }
        await self.bus.send_message("agent-confidence", msg_q)
        resp_q = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()

        # Score must decay from 0.6 toward 0.5
        self.assertLess(resp_q.payload["score"], 0.6)


class TestScheduler(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        keys_path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.token_authority = TokenAuthority(
            keys_path / "private.pem",
            keys_path / "public.pem",
        )
        self.agent = SchedulerAgent("agent-scheduler", self.bus, self.token_authority)
        self.agent.tick_interval = 0.05  # Faster tick for testing
        self.task = asyncio.create_task(self.agent.run())

        self.client_id = "supervisor-orchestrator"
        await self.bus.register(self.client_id, ["orchestrator.schedule", "scheduled.event"])
        self.client_queue = await self.bus.get_queue(self.client_id)

    async def asyncTearDown(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_add_and_tick(self):
        token = self.token_authority.create_token(self.client_id, ["schedule.add"])
        await asyncio.sleep(0.15)

        # Add scheduled task with 0.1s interval
        msg = {
            "sender": self.client_id,
            "receiver": "agent-scheduler",
            "correlation_id": "s-add",
            "token": token,
            "type": "schedule.add",
            "payload": {
                "task_id": "task-test-cron",
                "interval_seconds": 0.1,
                "receiver": self.client_id,
                "message_template": {"type": "scheduled.event", "payload": {"cron": "trigger"}},
            },
        }

        await self.bus.send_message("agent-scheduler", msg)
        resp = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()
        self.assertEqual(resp.payload["status"], "scheduled")

        # Wait for the scheduler to tick and fire the scheduled event
        triggered_msg = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()

        self.assertEqual(triggered_msg.payload["cron"], "trigger")
        self.assertEqual(triggered_msg.type, "scheduled.event")


class TestKernelAuditor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        keys_path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.token_authority = TokenAuthority(
            keys_path / "private.pem",
            keys_path / "public.pem",
        )
        self.agent = KernelAuditorAgent("agent-auditor", self.bus, self.token_authority)
        self.task = asyncio.create_task(self.agent.run())

        self.client_id = "supervisor-orchestrator"
        await self.bus.register(self.client_id, ["orchestrator.audit"])
        self.client_queue = await self.bus.get_queue(self.client_id)

    async def asyncTearDown(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_record_and_report(self):
        token = self.token_authority.create_token(self.client_id, ["audit.record", "audit.report"])
        await asyncio.sleep(0.15)

        # 1. Record metrics
        msg1 = {
            "sender": self.client_id,
            "receiver": "agent-auditor",
            "correlation_id": "r-1",
            "token": token,
            "type": "audit.record",
            "payload": {"agent_id": "test-agent", "response_time": 0.15, "status": "success"},
        }
        await self.bus.send_message("agent-auditor", msg1)
        resp1 = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()
        self.assertEqual(resp1.payload["status"], "success")

        msg2 = {
            "sender": self.client_id,
            "receiver": "agent-auditor",
            "correlation_id": "r-2",
            "token": token,
            "type": "audit.record",
            "payload": {"agent_id": "test-agent", "response_time": 0.25, "status": "success"},
        }
        await self.bus.send_message("agent-auditor", msg2)
        resp2 = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()

        # 2. Get Audit Report
        msg_rep = {
            "sender": self.client_id,
            "receiver": "agent-auditor",
            "correlation_id": "rep",
            "token": token,
            "type": "orchestrator.audit",
            "payload": {},
        }
        # Send query for report
        msg_rep["type"] = "audit.report"
        token_report = self.token_authority.create_token(self.client_id, ["audit.report"])
        msg_rep["token"] = token_report

        await self.bus.send_message("agent-auditor", msg_rep)
        resp_rep = await asyncio.wait_for(self.client_queue.get(), timeout=3.0)
        self.client_queue.task_done()

        report = resp_rep.payload["report"]
        self.assertIn("test-agent", report)
        self.assertEqual(report["test-agent"]["total_messages"], 2)
        self.assertEqual(report["test-agent"]["avg_response_time"], 0.20)
        self.assertEqual(report["test-agent"]["success_rate"], 1.0)


class TestBenchmarkAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        keys_path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.token_authority = TokenAuthority(
            keys_path / "private.pem",
            keys_path / "public.pem",
        )
        self.agent = BenchmarkAgent("agent-benchmark", self.bus, self.token_authority)
        self.task = asyncio.create_task(self.agent.run())

        self.client_id = "supervisor-orchestrator"
        await self.bus.register(self.client_id, ["orchestrator.benchmark"])
        self.client_queue = await self.bus.get_queue(self.client_id)

    async def asyncTearDown(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_run_with_mock_agents(self):
        token = self.token_authority.create_token(self.client_id, ["orchestrator.benchmark"])

        # Register simple echo agent to respond to benchmark prompts
        target_agent = SimpleEchoAgent("agent-demo", self.bus, self.token_authority)
        target_task = asyncio.create_task(target_agent.run())

        await asyncio.sleep(0.15)

        msg = {
            "sender": self.client_id,
            "receiver": "agent-benchmark",
            "correlation_id": "b-run",
            "token": token,
            "type": "orchestrator.benchmark",
            "payload": {},
        }
        # query benchmark.run
        msg["type"] = "benchmark.run"
        token_run = self.token_authority.create_token(self.client_id, ["benchmark.run"])
        msg["token"] = token_run

        await self.bus.send_message("agent-benchmark", msg)
        resp = await asyncio.wait_for(self.client_queue.get(), timeout=5.0)
        self.client_queue.task_done()

        scores = resp.payload["scores"]
        self.assertIn("agent-demo", scores)
        self.assertEqual(scores["agent-demo"], 1.0)  # Complete accuracy success

        # Tear down target
        target_task.cancel()
        await asyncio.gather(target_task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
