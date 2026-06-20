"""tests/test_phase13.py – Phase 13 Core Hardening Test Suite.

Covers:
  - TestJWTBinding        (3 tests) – token sender mismatch, match, jti in claims
  - TestWikiVersioning    (4 tests) – lock acquire/release, provisional write on contention,
                                      reconciliation merges, reconciliation quarantines conflicts
  - TestOllamaProxy       (4 tests) – request logged, response logged, audit file grows, __getattr__
  - TestAgentSpawner      (4 tests) – successful spawn, rejected by reviewer, fails benchmark,
                                      requires human approval
  - TestURLBlocklist      (3 tests) – blocked domain rejected, allowed domain passes, subdomain block
  - TestDashboardBinding  (5 tests) – localhost binding rejected, localhost accepted, CSP setup,
                                      CSRF rejected, CSRF accepted

All tests run in isolation with temporary directories and no real network calls.
Agents are always instantiated inside asyncio.run() to satisfy the running-event-loop requirement
imposed by BaseAgent.__init__ which calls asyncio.create_task().
"""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_bus():
    """Build a minimal mock MessageBus."""
    bus = MagicMock()
    bus.register = AsyncMock()
    bus.unregister = AsyncMock()
    bus.send_message = AsyncMock()
    bus.get_queue = AsyncMock(return_value=asyncio.Queue())
    bus.discover = AsyncMock(return_value=[])
    bus._capabilities = {}
    return bus


def _make_ta(tmp_dir: str):
    """Build a TokenAuthority with keys stored in tmp_dir."""
    from aerovyu.core.security import TokenAuthority
    return TokenAuthority(Path(tmp_dir) / "priv.pem", Path(tmp_dir) / "pub.pem")


# ---------------------------------------------------------------------------
# 1. TestJWTBinding
# ---------------------------------------------------------------------------

class TestJWTBinding(unittest.TestCase):
    """Validates token sender mismatch enforcement in BaseAgent.run."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ta = _make_ta(self.tmp)

    def test_jti_in_claims(self):
        """Every token should contain a 'jti' UUID claim."""
        token = self.ta.create_token("sess-1", ["demo.test"])
        claims = self.ta.verify_token(token, "demo.test")
        self.assertIn("jti", claims, "JWT must contain 'jti' claim")
        self.assertIsInstance(claims["jti"], str)
        self.assertEqual(len(claims["jti"]), 36)  # UUID4 format

    def test_agent_id_in_claims(self):
        """Token issued with agent_id should expose it in verified claims."""
        token = self.ta.create_token("sess-2", ["demo.test"], agent_id="my-agent")
        claims = self.ta.verify_token(token, "demo.test")
        self.assertEqual(claims.get("agent_id"), "my-agent")

    def test_token_mismatch_rejected(self):
        """BaseAgent.run should reject messages where sender != token's agent_id."""
        from aerovyu.agents.base import BaseAgent

        ta = self.ta
        responses = []

        class _TestAgent(BaseAgent):
            async def process(self, message):
                responses.append("PROCESSED")

        async def run_test():
            bus = _make_bus()
            q = asyncio.Queue()
            bus.get_queue = AsyncMock(return_value=q)

            async def capture_send(recv, m):
                payload = m.get("payload", {}) if isinstance(m, dict) else {}
                err = payload.get("error")
                responses.append(err)

            bus.send_message = capture_send

            agent = _TestAgent("target-agent", ["demo.test"], bus, ta)
            token = ta.create_token("sess-x", ["demo.test"], agent_id="other-agent")
            msg = {
                "sender": "attacker-agent",
                "receiver": "target-agent",
                "correlation_id": "corr-mismatch",
                "token": token,
                "type": "demo.test",
                "payload": {"task": "steal"},
            }
            q.put_nowait(msg)
            agent._running = True
            run_task = asyncio.create_task(agent.run())
            await asyncio.sleep(0.5)
            agent._running = False
            run_task.cancel()
            try:
                await run_task
            except asyncio.CancelledError:
                pass

        asyncio.run(run_test())
        self.assertNotIn("PROCESSED", responses, "Mismatched token should NOT reach process()")
        # Either the direct mismatch error OR the wrapped exception error should be present
        mismatch_found = any(
            r is not None and "Token sender mismatch" in str(r)
            for r in responses
        )
        self.assertTrue(mismatch_found, f"Mismatch error should be sent back. Got: {responses}")

    def test_token_match_accepted(self):
        """BaseAgent.run should process messages where sender == token's agent_id."""
        from aerovyu.agents.base import BaseAgent

        ta = self.ta
        processed = []

        class _TestAgent(BaseAgent):
            async def process(self, message):
                processed.append(True)

        async def run_test():
            bus = _make_bus()
            q = asyncio.Queue()
            bus.get_queue = AsyncMock(return_value=q)
            bus.send_message = AsyncMock()

            agent = _TestAgent("tgt-agent", ["demo.test"], bus, ta)
            token = ta.create_token("sess-y", ["demo.test"], agent_id="legit-sender")
            msg = {
                "sender": "legit-sender",
                "receiver": "tgt-agent",
                "correlation_id": "corr-match",
                "token": token,
                "type": "demo.test",
                "payload": {"task": "ok"},
            }
            q.put_nowait(msg)
            agent._running = True
            run_task = asyncio.create_task(agent.run())
            await asyncio.sleep(0.5)
            agent._running = False
            run_task.cancel()
            try:
                await run_task
            except asyncio.CancelledError:
                pass

        asyncio.run(run_test())
        self.assertTrue(len(processed) > 0, "Matching token should reach process()")


# ---------------------------------------------------------------------------
# 2. TestWikiVersioning
# ---------------------------------------------------------------------------

class TestWikiVersioning(unittest.TestCase):
    """Validates wiki locking, provisional writes, and reconciliation."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _pr(self):
        """Returns a context-manager patch for PROJECT_ROOT."""
        return patch("aerovyu.core.wiki_helper.PROJECT_ROOT", Path(self.tmp))

    def test_lock_acquire_release(self):
        """Acquiring a lock should succeed; acquiring again should fail until released."""
        from aerovyu.core.wiki_helper import acquire_wiki_lock, release_wiki_lock
        with self._pr():
            aid = "test-wiki-lock-agent"
            result_a = acquire_wiki_lock(aid)
            result_b = acquire_wiki_lock(aid)  # Already held
            release_wiki_lock(aid)
            result_c = acquire_wiki_lock(aid)  # Available again
            release_wiki_lock(aid)

        self.assertTrue(result_a)
        self.assertFalse(result_b)
        self.assertTrue(result_c)

    def test_provisional_write_on_contention(self):
        """When lock is held, append_wiki_entry writes to provisional.md."""
        from aerovyu.core.wiki_helper import acquire_wiki_lock, release_wiki_lock, append_wiki_entry
        with self._pr():
            aid = "prov-test-agent"
            acquire_wiki_lock(aid)
            append_wiki_entry(aid, {
                "correlation_id": "prov-corr-1",
                "timestamp": "2025-01-01T00:00:00Z",
                "error_type": "TestError",
                "context": "test context",
                "resolution": "test resolution",
            })
            prov_file = Path(self.tmp) / "wiki" / aid / "provisional.md"
            wiki_file = Path(self.tmp) / "wiki" / aid / "wiki.md"
            prov_exists = prov_file.exists()
            wiki_content = wiki_file.read_text(encoding="utf-8") if wiki_file.exists() else ""
            release_wiki_lock(aid)

        self.assertTrue(prov_exists, "provisional.md should be created on lock contention")
        self.assertNotIn("prov-corr-1", wiki_content)
        self.assertIn("prov-corr-1", prov_file.read_text(encoding="utf-8"))

    def test_reconciliation_merges(self):
        """reconcile_provisional_writes should merge non-conflicting provisional entries."""
        from aerovyu.core.wiki_helper import reconcile_provisional_writes
        with self._pr():
            aid = "reconcile-merge-agent"
            agent_dir = Path(self.tmp) / "wiki" / aid
            agent_dir.mkdir(parents=True, exist_ok=True)
            prov_file = agent_dir / "provisional.md"
            with open(prov_file, "w", encoding="utf-8") as f:
                f.write(f"# {aid} Provisional Wiki Entries\n\n")
                f.write("### [ERROR_RESOLVED] Correlation ID: prov-new-corr\n")
                f.write("- **Timestamp:** 2025-01-01T00:00:00Z\n")
                f.write("- **Error Type:** MergeableError\n")
                f.write("- **Context:** test\n")
                f.write("- **Resolution Strategy:** auto\n")
                f.write("- **Validation:** Pending\n\n")

            stats = reconcile_provisional_writes(aid)
            wiki_file = Path(self.tmp) / "wiki" / aid / "wiki.md"
            wiki_content = wiki_file.read_text(encoding="utf-8")

        self.assertEqual(stats["merged"], 1)
        self.assertEqual(stats["quarantined"], 0)
        self.assertIn("prov-new-corr", wiki_content)

    def test_reconciliation_quarantines_conflicts(self):
        """reconcile_provisional_writes should quarantine duplicate correlation IDs."""
        from aerovyu.core.wiki_helper import reconcile_provisional_writes
        with self._pr():
            aid = "reconcile-conflict-agent"
            agent_dir = Path(self.tmp) / "wiki" / aid
            agent_dir.mkdir(parents=True, exist_ok=True)

            wiki_file = agent_dir / "wiki.md"
            with open(wiki_file, "w", encoding="utf-8") as f:
                f.write(f"# {aid} Knowledge Wiki\n\n")
                f.write("### [ERROR_RESOLVED] Correlation ID: existing-corr-99\n")
                f.write("- **Timestamp:** 2025-01-01T00:00:00Z\n")
                f.write("- **Error Type:** OldError\n")
                f.write("- **Context:** ctx\n")
                f.write("- **Resolution Strategy:** old fix\n")
                f.write("- **Validation:** Done\n\n")

            prov_file = agent_dir / "provisional.md"
            with open(prov_file, "w", encoding="utf-8") as f:
                f.write(f"# {aid} Provisional\n\n")
                f.write("### [ERROR_RESOLVED] Correlation ID: existing-corr-99\n")
                f.write("- **Timestamp:** 2025-01-02T00:00:00Z\n")
                f.write("- **Error Type:** OldError\n")
                f.write("- **Context:** duplicate\n")
                f.write("- **Resolution Strategy:** conflict\n")
                f.write("- **Validation:** Pending\n\n")

            stats = reconcile_provisional_writes(aid)
            quarantine_file = agent_dir / "quarantine.md"
            quarantine_content = quarantine_file.read_text(encoding="utf-8")

        self.assertEqual(stats["quarantined"], 1)
        self.assertEqual(stats["merged"], 0)
        self.assertIn("existing-corr-99", quarantine_content)


# ---------------------------------------------------------------------------
# 3. TestOllamaProxy
# ---------------------------------------------------------------------------

class TestOllamaProxy(unittest.TestCase):
    """Validates OllamaProxy audit logging behaviour."""

    def _make_mock_worker(self):
        worker = MagicMock()
        worker._offline = False
        worker._model_name = "test-model"
        worker.enqueue = AsyncMock(return_value={"content": "test response", "mock": False})
        return worker

    def test_request_logged(self):
        """A request record should be appended to the audit log."""
        from aerovyu.core.ollama_proxy import OllamaProxy
        with tempfile.TemporaryDirectory() as tmp:
            audit_path = os.path.join(tmp, "audit.jsonl")
            proxy = OllamaProxy(self._make_mock_worker(), audit_log_path=audit_path)

            async def go():
                await proxy.enqueue("sys", "usr", agent_id="a1", capability="cap1")

            asyncio.run(go())

            with open(audit_path, encoding="utf-8") as f:
                lines = [json.loads(l) for l in f if l.strip()]

            req_records = [l for l in lines if l.get("event") == "llm_request"]
            self.assertTrue(len(req_records) >= 1)
            self.assertEqual(req_records[0]["agent_id"], "a1")
            self.assertEqual(req_records[0]["capability"], "cap1")

    def test_response_logged(self):
        """A response record should be appended to the audit log."""
        from aerovyu.core.ollama_proxy import OllamaProxy
        with tempfile.TemporaryDirectory() as tmp:
            audit_path = os.path.join(tmp, "audit.jsonl")
            proxy = OllamaProxy(self._make_mock_worker(), audit_log_path=audit_path)

            async def go():
                await proxy.enqueue("sys", "usr", agent_id="a2", capability="cap2")

            asyncio.run(go())

            with open(audit_path, encoding="utf-8") as f:
                lines = [json.loads(l) for l in f if l.strip()]

            resp_records = [l for l in lines if l.get("event") == "llm_response"]
            self.assertTrue(len(resp_records) >= 1)
            self.assertEqual(resp_records[0]["agent_id"], "a2")
            self.assertIn("success", resp_records[0])

    def test_audit_file_grows(self):
        """Each call should add exactly 2 records (one request + one response)."""
        from aerovyu.core.ollama_proxy import OllamaProxy
        with tempfile.TemporaryDirectory() as tmp:
            audit_path = os.path.join(tmp, "audit.jsonl")
            proxy = OllamaProxy(self._make_mock_worker(), audit_log_path=audit_path)

            async def go():
                for _ in range(3):
                    await proxy.enqueue("sys", "usr", agent_id="a3", capability="cap3")

            asyncio.run(go())

            with open(audit_path, encoding="utf-8") as f:
                lines = [l for l in f if l.strip()]

            self.assertEqual(len(lines), 6, "3 calls × 2 records each = 6 lines")

    def test_getattr_delegation(self):
        """OllamaProxy.__getattr__ should delegate to the underlying worker."""
        from aerovyu.core.ollama_proxy import OllamaProxy
        worker = self._make_mock_worker()
        worker.custom_attr = "sentinel_value"
        proxy = OllamaProxy(worker, audit_log_path=os.devnull)
        self.assertEqual(proxy.custom_attr, "sentinel_value")
        self.assertFalse(proxy._offline)


# ---------------------------------------------------------------------------
# 4. TestAgentSpawner
# ---------------------------------------------------------------------------

class TestAgentSpawner(unittest.TestCase):
    """Tests the autonomous agent spawning pipeline."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ta = _make_ta(self.tmp)

    def _make_staged_file(self, staging_dir: str, name: str = "test_agent.py") -> str:
        path = Path(staging_dir) / name
        path.write_text("# generated agent\nclass TestAgent: pass\n", encoding="utf-8")
        return str(path)

    def _build_bus_with_responses(self, arch_resp=None, reviewer_resp=None, bench_resp=None):
        """Builds a bus that injects canned responses into temp queues."""
        bus = MagicMock()
        bus.register = AsyncMock()
        bus.unregister = AsyncMock()
        bus.discover = AsyncMock(return_value=[])
        bus._capabilities = {}

        queues: Dict[str, asyncio.Queue] = {}

        async def get_queue(agent_id):
            if agent_id not in queues:
                queues[agent_id] = asyncio.Queue()
            return queues[agent_id]

        bus.get_queue = get_queue

        async def send_message(receiver, msg):
            sender = msg.get("sender", "")
            if sender not in queues:
                queues[sender] = asyncio.Queue()
            q = queues[sender]
            if "agent-architect" in str(receiver) and arch_resp is not None:
                q.put_nowait({"payload": arch_resp})
            elif "code-reviewer" in str(receiver) and reviewer_resp is not None:
                q.put_nowait({"payload": reviewer_resp})
            elif "agent-benchmark" in str(receiver) and bench_resp is not None:
                q.put_nowait({"payload": bench_resp})
            # auditor/spawned events are fire-and-forget

        bus.send_message = send_message
        return bus

    def test_spawn_successful(self):
        """Full successful spawn: generate → review → benchmark → move."""
        from aerovyu.agents.orchestration.agent_spawner import AgentSpawner

        staging_dir = Path(self.tmp) / "staging"
        staging_dir.mkdir(exist_ok=True)
        staged = self._make_staged_file(str(staging_dir))

        arch_resp = {"status": "success", "staged_file": staged, "file_path": staged}
        review_resp = {"status": "approved"}
        bench_resp = {"status": "success"}
        bus = self._build_bus_with_responses(arch_resp, review_resp, bench_resp)
        ta = self.ta
        results: list = []

        async def go():
            spawner = AgentSpawner("agent-spawner", bus, ta)
            spawner._staging_dir = staging_dir

            async def capture(msg, payload):
                results.append(payload)

            spawner.send_response = capture

            token = ta.create_token("test-sess", ["orchestrator.spawn"])
            msg = {
                "sender": "test-sess",
                "receiver": "agent-spawner",
                "correlation_id": "c-spawn-1",
                "token": token,
                "type": "orchestrator.spawn",
                "payload": {
                    "brief": "An agent that fetches RSS feeds.",
                    "agent_name": "RSSFetcherAgent",
                    "capability": "data.rss",
                },
            }
            await spawner.process(msg)

        asyncio.run(go())
        self.assertTrue(len(results) > 0)
        self.assertEqual(results[0].get("status"), "success")

    def test_spawn_rejected_by_reviewer(self):
        """Spawn fails when CodeReviewer rejects the generated file."""
        from aerovyu.agents.orchestration.agent_spawner import AgentSpawner

        staging_dir = Path(self.tmp) / "staging2"
        staging_dir.mkdir(exist_ok=True)
        staged = self._make_staged_file(str(staging_dir), "bad_agent.py")

        arch_resp = {"status": "success", "staged_file": staged}
        review_resp = {"status": "rejected", "feedback": "Security vulnerability detected."}
        bus = self._build_bus_with_responses(arch_resp, review_resp, None)
        ta = self.ta
        results: list = []

        async def go():
            spawner = AgentSpawner("spawner-2", bus, ta)
            async def capture(msg, payload):
                results.append(payload)
            spawner.send_response = capture
            token = ta.create_token("sess-r", ["orchestrator.spawn"])
            msg = {
                "sender": "sess-r",
                "receiver": "spawner-2",
                "correlation_id": "c-spawn-2",
                "token": token,
                "type": "orchestrator.spawn",
                "payload": {"brief": "bad agent", "agent_name": "BadAgent", "capability": "data.bad"},
            }
            await spawner.process(msg)

        asyncio.run(go())
        self.assertTrue(len(results) > 0)
        self.assertEqual(results[0].get("status"), "error")
        self.assertEqual(results[0].get("stage"), "review")

    def test_spawn_fails_benchmark(self):
        """Spawn fails when BenchmarkAgent returns failure."""
        from aerovyu.agents.orchestration.agent_spawner import AgentSpawner

        staging_dir = Path(self.tmp) / "staging3"
        staging_dir.mkdir(exist_ok=True)
        staged = self._make_staged_file(str(staging_dir), "bench_fail.py")

        arch_resp = {"status": "success", "staged_file": staged}
        review_resp = {"status": "approved"}
        bench_resp = {"status": "failure", "results": "All tests failed."}
        bus = self._build_bus_with_responses(arch_resp, review_resp, bench_resp)
        ta = self.ta
        results: list = []

        async def go():
            spawner = AgentSpawner("spawner-3", bus, ta)
            async def capture(msg, payload):
                results.append(payload)
            spawner.send_response = capture
            token = ta.create_token("sess-b", ["orchestrator.spawn"])
            msg = {
                "sender": "sess-b",
                "receiver": "spawner-3",
                "correlation_id": "c-spawn-3",
                "token": token,
                "type": "orchestrator.spawn",
                "payload": {"brief": "benchmark fail", "agent_name": "BenchFailAgent", "capability": "data.benchfail"},
            }
            await spawner.process(msg)

        asyncio.run(go())
        self.assertTrue(len(results) > 0)
        self.assertEqual(results[0].get("status"), "error")
        self.assertEqual(results[0].get("stage"), "benchmark")

    def test_spawn_requires_human_approval(self):
        """Spawn with restricted capability is rejected on timeout."""
        from aerovyu.agents.orchestration.agent_spawner import AgentSpawner
        import aerovyu.agents.orchestration.agent_spawner as _mod

        staging_dir = Path(self.tmp) / "staging4"
        staging_dir.mkdir(exist_ok=True)
        staged = self._make_staged_file(str(staging_dir), "restricted_agent.py")

        arch_resp = {"status": "success", "staged_file": staged}
        review_resp = {"status": "approved"}
        bench_resp = {"status": "success"}
        bus = self._build_bus_with_responses(arch_resp, review_resp, bench_resp)
        ta = self.ta
        results: list = []

        async def go():
            original = _mod._HUMAN_APPROVAL_TIMEOUT
            _mod._HUMAN_APPROVAL_TIMEOUT = 0.1  # Force quick timeout
            try:
                spawner = AgentSpawner("spawner-4", bus, ta)
                async def capture(msg, payload):
                    results.append(payload)
                spawner.send_response = capture
                with patch.dict(os.environ, {"AEROVYU_RESTRICTED_CAPABILITIES": "restricted"}):
                    token = ta.create_token("sess-h", ["orchestrator.spawn"])
                    msg = {
                        "sender": "sess-h",
                        "receiver": "spawner-4",
                        "correlation_id": "c-spawn-4",
                        "token": token,
                        "type": "orchestrator.spawn",
                        "payload": {
                            "brief": "restricted capability agent",
                            "agent_name": "RestrictedAgent",
                            "capability": "restricted.dangerous",
                        },
                    }
                    await spawner.process(msg)
            finally:
                _mod._HUMAN_APPROVAL_TIMEOUT = original

        asyncio.run(go())
        self.assertTrue(len(results) > 0)
        self.assertEqual(results[0].get("status"), "error")
        self.assertEqual(results[0].get("stage"), "human_veto")


# ---------------------------------------------------------------------------
# 5. TestURLBlocklist
# ---------------------------------------------------------------------------

class TestURLBlocklist(unittest.TestCase):
    """Validates WebScraperAgent domain blocklist enforcement."""

    def _make_scraper(self, blocked_domains: List[str]):
        """Must be called inside asyncio.run() — creates agent in event loop."""
        from aerovyu.agents.data_intake.web_scraper import WebScraperAgent
        ta_tmp = tempfile.mkdtemp()
        ta = _make_ta(ta_tmp)
        bus = _make_bus()
        agent = WebScraperAgent("test-scraper", bus, ta)
        agent._blocked_domains = [d.lower() for d in blocked_domains]
        return agent, ta

    def test_blocked_domain_rejected(self):
        """Requests to a blocked domain should return 'Domain is blocked.' error."""
        responses: list = []

        async def go():
            agent, ta = self._make_scraper(["evil.com"])
            token = ta.create_token("sess", ["data.scrape"])

            async def capture(m, p):
                responses.append(p)

            agent.send_response = capture
            msg = {
                "sender": "sess",
                "receiver": "test-scraper",
                "correlation_id": "c-block-1",
                "token": token,
                "type": "data.scrape",
                "payload": {"url": "http://evil.com/page"},
            }
            await agent.process(msg)

        asyncio.run(go())
        self.assertTrue(len(responses) > 0)
        self.assertEqual(responses[0].get("error"), "Domain is blocked.")

    def test_allowed_domain_passes(self):
        """Requests to non-blocked domains should not hit the blocklist."""
        results: list = []

        async def go():
            agent, ta = self._make_scraper(["evil.com"])
            token = ta.create_token("sess", ["data.scrape"])

            async def capture(m, p):
                results.append(p)

            agent.send_response = capture
            msg = {
                "sender": "sess",
                "receiver": "test-scraper",
                "correlation_id": "c-block-2",
                "token": token,
                "type": "data.scrape",
                "payload": {"url": "http://safe-example.org/page"},
            }
            await agent.process(msg)

        asyncio.run(go())
        # May get SSRF or network error, but NOT a blocklist error
        if results:
            self.assertNotEqual(results[0].get("error"), "Domain is blocked.")

    def test_subdomain_block(self):
        """A subdomain of a blocked domain should also be blocked."""
        responses: list = []

        async def go():
            agent, ta = self._make_scraper(["malware.net"])
            token = ta.create_token("sess", ["data.scrape"])

            async def capture(m, p):
                responses.append(p)

            agent.send_response = capture
            msg = {
                "sender": "sess",
                "receiver": "test-scraper",
                "correlation_id": "c-block-3",
                "token": token,
                "type": "data.scrape",
                "payload": {"url": "http://sub.malware.net/payload"},
            }
            await agent.process(msg)

        asyncio.run(go())
        self.assertTrue(len(responses) > 0)
        self.assertEqual(responses[0].get("error"), "Domain is blocked.")


# ---------------------------------------------------------------------------
# 6. TestDashboardBinding
# ---------------------------------------------------------------------------

class TestDashboardBinding(unittest.TestCase):
    """Validates WebUIAgent security constraints."""

    def _make_web_ui_agent(self, host="127.0.0.1", port=18000):
        """Must be called inside asyncio.run()."""
        from aerovyu.agents.ui.web_ui_agent import WebUIAgent
        ta_tmp = tempfile.mkdtemp()
        ta = _make_ta(ta_tmp)
        bus = _make_bus()
        return WebUIAgent("test-webui", bus, ta, host=host, port=port)

    def test_localhost_binding(self):
        """WebUIAgent must reject non-localhost host configuration."""
        async def go():
            with self.assertRaises(ValueError) as ctx:
                self._make_web_ui_agent(host="0.0.0.0")
            self.assertIn("127.0.0.1", str(ctx.exception))

        asyncio.run(go())

    def test_localhost_accepted(self):
        """WebUIAgent should initialize without error for 127.0.0.1."""
        async def go():
            try:
                agent = self._make_web_ui_agent(host="127.0.0.1")
                self.assertEqual(agent.host, "127.0.0.1")
            except Exception as e:
                self.fail(f"127.0.0.1 should be accepted, got: {e}")

        asyncio.run(go())

    def test_csrf_token_exists(self):
        """WebUIAgent init should create a per-startup CSRF token."""
        async def go():
            agent = self._make_web_ui_agent()
            self.assertTrue(hasattr(agent, "_csrf_token"))
            self.assertIsInstance(agent._csrf_token, str)
            self.assertEqual(len(agent._csrf_token), 36)  # UUID4

        asyncio.run(go())

    def test_csrf_rejected_without_token(self):
        """POST /api/chat/send should return 403 if X-AeroVyu-Session header is missing."""
        from fastapi.testclient import TestClient

        async def setup():
            return self._make_web_ui_agent()

        # We need the agent object from inside the loop, then use TestClient synchronously
        loop = asyncio.new_event_loop()
        try:
            agent = loop.run_until_complete(setup())
        finally:
            loop.close()

        client = TestClient(agent.app, raise_server_exceptions=False)
        resp = client.post("/api/chat/send", json={"message": "hello"})
        self.assertEqual(resp.status_code, 403)

    def test_csrf_accepted_with_valid_token(self):
        """POST /api/chat/send should succeed with correct X-AeroVyu-Session header."""
        from fastapi.testclient import TestClient

        loop = asyncio.new_event_loop()
        try:
            agent = loop.run_until_complete(asyncio.coroutine(lambda: self._make_web_ui_agent())())
        except Exception:
            # Fallback for Python 3.11+
            async def _setup():
                return self._make_web_ui_agent()
            agent = loop.run_until_complete(_setup())
        finally:
            loop.close()

        client = TestClient(agent.app, raise_server_exceptions=False)
        resp = client.post(
            "/api/chat/send",
            json={"message": "hello"},
            headers={"X-AeroVyu-Session": agent._csrf_token},
        )
        self.assertNotEqual(resp.status_code, 403)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    unittest.main()
