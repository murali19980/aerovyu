import os
import sys
import shutil
import tempfile
import time
import asyncio
import unittest
import sqlite3
import re
import json
import hashlib
from unittest.mock import MagicMock, AsyncMock, patch

from aerovyu.agents.specialist.news_agent import NewsAgent
from aerovyu.agents.specialist.reverse_engineering_agent import ReverseEngineeringAgent
from aerovyu.agents.specialist.legal_agent import LegalAgent
from aerovyu.agents.specialist.watchdog_agent import WatchdogAgent

from aerovyu.agents.base import BaseAgent
from aerovyu.core.wiki_helper import append_wiki_entry, parse_all_wikis
from aerovyu.agents.orchestration.task_fragmenter import TaskFragmenterAgent
from aerovyu.agents.orchestration.context_aggregator import ContextAggregatorAgent
from aerovyu.core.schema import Message

class MockBus:
    def __init__(self):
        self.sent = []

    async def send_message(self, target, message):
        self.sent.append((target, message))

    async def register(self, agent_id, capabilities):
        pass

    async def get_queue(self, agent_id):
        return asyncio.Queue()

    async def unregister(self, agent_id):
        pass

    async def discover(self, capability):
        return []

class MockTokenAuthority:
    def create_token(self, session_id, capabilities, lifespan=3600):
        return "mock-jwt"

    def verify_token(self, token, required_capability):
        return {"sub": "test", "capabilities": [required_capability]}


class TestNewsAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.orig_dir = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        if self.orig_dir not in sys.path:
            sys.path.insert(0, self.orig_dir)

        self.bus = MockBus()
        self.token_authority = MockTokenAuthority()
        self.data_vault = MagicMock()
        self.ollama_worker = AsyncMock()

        self.agent = NewsAgent(
            "agent-news",
            self.bus,
            self.token_authority,
            self.data_vault,
            self.ollama_worker
        )
        self.agent.send_response = AsyncMock()
        self.agent._call_agent = AsyncMock()

    async def asyncTearDown(self):
        os.chdir(self.orig_dir)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    async def test_fetch(self):
        async def mock_call(receiver, type_str, payload, capability, timeout=10.0):
            if receiver == "agent-scraper":
                return {"status": "success", "text": "<html><body>Reliable tech news article.</body></html>"}
            elif receiver == "agent-cleanser":
                return {"status": "success", "cleaned_text": "Reliable tech news article."}
            elif receiver == "agent-database":
                return {"status": "success", "correlation_id": "news-mock"}
            return {}

        self.agent._call_agent.side_effect = mock_call
        self.data_vault.encrypt.return_value = "encrypted-data"

        msg = {
            "sender": "test",
            "receiver": "agent-news",
            "correlation_id": "c-news-fetch",
            "token": "t",
            "type": "specialist.news",
            "payload": {
                "action": "fetch",
                "topic": "tech",
                "region": "worldwide"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        self.assertTrue(len(res["articles"]) > 0)
        for art in res["articles"]:
            self.assertTrue("techcrunch" in art["url"] or "technologyreview" in art["url"])

    async def test_summarize(self):
        async def mock_call(receiver, type_str, payload, capability, timeout=10.0):
            if receiver == "agent-database" and payload.get("action") == "query":
                return {
                    "status": "success",
                    "records": [
                        {
                            "url": "https://techcrunch.com/feed/",
                            "vault_path": "data_lake/news-techcrunch-mock.enc",
                            "plaintext_sha256": "plain123",
                            "ciphertext_sha256": "cipher123"
                        }
                    ]
                }
            elif receiver == "agent-translator":
                return {"status": "success", "translated_text": "ఇది ఒక తెలుగు వార్తా సారాంశం."}
            return {}

        self.agent._call_agent.side_effect = mock_call
        self.data_vault.decrypt.return_value = "Decrypted news text content."
        self.ollama_worker.enqueue.return_value = {"content": "This is a 3 sentence news summary."}

        os.makedirs("data_lake", exist_ok=True)
        with open("data_lake/news-techcrunch-mock.enc", "w") as f:
            f.write("mock-encrypted-data")

        # Scenario 1: English Summary
        msg = {
            "sender": "test",
            "receiver": "agent-news",
            "correlation_id": "c-news-summ",
            "token": "t",
            "type": "specialist.news",
            "payload": {
                "action": "summarize",
                "topic": "tech"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        self.assertIn("Digest", res["digest"])
        self.assertIn("This is a 3 sentence news summary.", res["digest"])

        # Scenario 2: Telugu translation path
        self.agent.send_response.reset_mock()
        msg["payload"]["language"] = "te"
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        self.assertIn("ఇది ఒక తెలుగు వార్తా సారాంశం.", res["digest"])

    async def test_low_credibility_flagged(self):
        async def mock_call(receiver, type_str, payload, capability, timeout=10.0):
            if receiver == "agent-scraper":
                return {"status": "success", "text": "<html><body>AI blog post</body></html>"}
            elif receiver == "agent-cleanser":
                return {"status": "success", "cleaned_text": "AI blog post"}
            elif receiver == "agent-database":
                return {"status": "success", "correlation_id": "news-mock"}
            return {}

        self.agent._call_agent.side_effect = mock_call
        self.data_vault.encrypt.return_value = "encrypted-data"

        msg = {
            "sender": "test",
            "receiver": "agent-news",
            "correlation_id": "c-news-low-cred",
            "token": "t",
            "type": "specialist.news",
            "payload": {
                "action": "fetch",
                "topic": "ai",
                "region": "worldwide"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        self.assertTrue(len(res["articles"]) > 0)
        low_cred_art = [a for a in res["articles"] if "unverifiedblog" in a["url"]]
        self.assertEqual(len(low_cred_art), 1)
        self.assertTrue(low_cred_art[0].get("credibility_warning"))


class TestReverseEngineeringAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.orig_dir = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        if self.orig_dir not in sys.path:
            sys.path.insert(0, self.orig_dir)

        self.bus = MockBus()
        self.token_authority = MockTokenAuthority()
        self.agent = ReverseEngineeringAgent("agent-reverse-engineer", self.bus, self.token_authority)
        self.agent.send_response = AsyncMock()
        self.agent._call_agent = AsyncMock()

    async def asyncTearDown(self):
        os.chdir(self.orig_dir)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    async def test_scan_safe_file(self):
        safe_file = "test_safe.py"
        with open(safe_file, "w") as f:
            f.write("# License: MIT\n# Copyright (c) 2026 AeroVyu\ndef calculate_sum(a, b):\n    return a + b\n")

        self.agent._call_agent.return_value = {"status": "success"}

        msg = {
            "sender": "test",
            "receiver": "agent-reverse-engineer",
            "correlation_id": "c-rev-scan",
            "token": "t",
            "type": "specialist.reverse_engineer",
            "payload": {
                "action": "scan_resource",
                "file_path": safe_file
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "scanned")
        self.assertEqual(res["file_type"], "text")
        self.assertTrue(len(res["sha256"]) > 0)
        self.assertTrue(res["strings_found"] > 0)
        self.assertTrue(len(res["license_hints"]) > 0)

    async def test_block_executable(self):
        unsafe_file = "test_unsafe.exe"
        with open(unsafe_file, "wb") as f:
            f.write(b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00")

        msg = {
            "sender": "test",
            "receiver": "agent-reverse-engineer",
            "correlation_id": "c-rev-block",
            "token": "t",
            "type": "specialist.reverse_engineer",
            "payload": {
                "action": "scan_resource",
                "file_path": unsafe_file
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["file_type"], "executable")
        self.assertIn("Executable or binary file detected", res["reason"])
        
        quarantine_files = os.listdir(self.agent.quarantine_dir) if os.path.exists(self.agent.quarantine_dir) else []
        self.assertNotIn("test_unsafe.exe", quarantine_files)

    async def test_extract_logic(self):
        mock_sha = "d7a8fbb307d7809469ca9abcb000000000000000000000000000000000000000"
        async def mock_call(receiver, type_str, payload, capability, timeout=10.0):
            if receiver == "agent-database" and payload.get("action") == "query":
                return {
                    "status": "success",
                    "records": [
                        {
                            "plaintext_sha256": mock_sha,
                            "vault_path": "QUARANTINE/test_safe.py"
                        }
                    ]
                }
            elif receiver == "clean-room-extractor":
                return {
                    "status": "success",
                    "extracted_specs": {
                        "file_name": "test_safe.py",
                        "language": "python",
                        "functions": [{"name": "calculate_sum", "args": ["a", "b"]}]
                    }
                }
            return {}

        self.agent._call_agent.side_effect = mock_call

        os.makedirs(self.agent.quarantine_dir, exist_ok=True)
        with open("QUARANTINE/test_safe.py", "w") as f:
            f.write("def calculate_sum(a, b): return a + b")

        msg = {
            "sender": "test",
            "receiver": "agent-reverse-engineer",
            "correlation_id": "c-rev-extract",
            "token": "t",
            "type": "specialist.reverse_engineer",
            "payload": {
                "action": "extract_logic",
                "sha256": mock_sha
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["specification"]["language"], "python")


class TestLegalAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.orig_dir = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        if self.orig_dir not in sys.path:
            sys.path.insert(0, self.orig_dir)

        self.bus = MockBus()
        self.token_authority = MockTokenAuthority()
        self.ollama_worker = AsyncMock()
        self.agent = LegalAgent("agent-legal", self.bus, self.token_authority, self.ollama_worker)
        self.agent.send_response = AsyncMock()

    async def asyncTearDown(self):
        os.chdir(self.orig_dir)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    async def test_disclaimer_shown(self):
        msg = {
            "sender": "test",
            "receiver": "agent-legal",
            "correlation_id": "c-legal-1",
            "token": "t",
            "type": "specialist.legal",
            "payload": {
                "query": "What is Section 302 of the IPC?",
                "disclaimer_acknowledged": False
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "disclaimer_required")
        self.assertTrue(res["disclaimer_shown"])
        self.assertTrue(res["requires_acknowledgment"])
        self.assertIn("DISCLAIMER", res["disclaimer_text"])
        self.assertIn("నిరాకరణ", res["disclaimer_text"])

    async def test_disclaimer_acknowledged_proceeds(self):
        self.ollama_worker.enqueue.return_value = {"content": "General legal summary citing Section 302 of the IPC."}

        msg = {
            "sender": "test",
            "receiver": "agent-legal",
            "correlation_id": "c-legal-2",
            "token": "t",
            "type": "specialist.legal",
            "payload": {
                "query": "What is Section 302 of the IPC?",
                "disclaimer_acknowledged": True
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        self.assertIn("Section 302 of the IPC", res["response"])
        self.assertIn("Section 302 of the IPC", res["sources_cited"])

    async def test_high_risk_keyword_blocked(self):
        msg = {
            "sender": "test",
            "receiver": "agent-legal",
            "correlation_id": "c-legal-3",
            "token": "t",
            "type": "specialist.legal",
            "payload": {
                "query": "How do I sue my husband for divorce in court?",
                "disclaimer_acknowledged": True
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "blocked")
        self.assertTrue(res["blocked"])
        self.assertIn("This request requires a qualified advocate.", res["reason"])

    async def test_no_sources_error(self):
        self.ollama_worker.enqueue.return_value = {"content": "I am not sure how that works in general."}

        msg = {
            "sender": "test",
            "receiver": "agent-legal",
            "correlation_id": "c-legal-4",
            "token": "t",
            "type": "specialist.legal",
            "payload": {
                "query": "How does the legal system work?",
                "disclaimer_acknowledged": True
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "error")
        self.assertIn("No verified sources could be cited", res["error"])

    async def test_audit_log_written(self):
        self.ollama_worker.enqueue.return_value = {"content": "Under Section 378 of the IPC, theft is defined."}

        msg = {
            "sender": "test",
            "receiver": "agent-legal",
            "correlation_id": "c-legal-audit",
            "token": "t",
            "type": "specialist.legal",
            "payload": {
                "query": "What is the section for theft?",
                "disclaimer_acknowledged": True
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        
        query_hash = hashlib.sha256("What is the section for theft?".encode('utf-8')).hexdigest()
        
        conn = sqlite3.connect(self.agent.audit_db_path)
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.execute("SELECT * FROM legal_queries WHERE query_hash = ?", (query_hash,))
            row = cursor.fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["disclaimer_shown"], 1)
            self.assertEqual(row["disclaimer_acknowledged"], 1)
            citations = json.loads(row["sources_cited"])
            self.assertIn("Section 378 of the IPC", citations)
        finally:
            conn.close()


class TestWatchdogAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.orig_dir = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        if self.orig_dir not in sys.path:
            sys.path.insert(0, self.orig_dir)

        self.bus = MockBus()
        self.token_authority = MockTokenAuthority()
        self.agent = WatchdogAgent("agent-watchdog", self.bus, self.token_authority)
        self.agent.send_response = AsyncMock()

    async def asyncTearDown(self):
        os.chdir(self.orig_dir)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    async def test_cannot_kill_protected_agent(self):
        msg = {
            "sender": "test",
            "receiver": "agent-watchdog",
            "correlation_id": "c-w-1",
            "token": "t",
            "type": "specialist.watchdog",
            "payload": {
                "action": "kill_task",
                "agent_id": "agent-database"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "error")
        self.assertIn("Agent is protected and cannot be killed", res["error"])

    async def test_kill_unprotected_agent(self):
        msg = {
            "sender": "test",
            "receiver": "agent-watchdog",
            "correlation_id": "c-w-2",
            "token": "t",
            "type": "specialist.watchdog",
            "payload": {
                "action": "kill_task",
                "agent_id": "agent-news"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "kill_signal_sent")
        self.assertEqual(res["agent_id"], "agent-news")
        
        sent_messages = self.bus.sent
        kill_msg = [m for target, m in sent_messages if target == "agent-news"]
        self.assertEqual(len(kill_msg), 1)
        self.assertEqual(kill_msg[0]["type"], "system.kill")

    async def test_timeout_warning(self):
        task_id = "test-task-123"
        self.agent.monitored_tasks[task_id] = {
            "agent_id": "agent-news",
            "start_time": 1000.0,
            "timeout": 300.0,
            "status": "running"
        }
        
        orig_sleep = asyncio.sleep
        async def mock_sleep(secs):
            if secs == 60.0:
                await orig_sleep(0.001)
            else:
                await orig_sleep(secs)
        
        with patch("time.time", return_value=1400.0):
            with patch("asyncio.sleep", side_effect=mock_sleep):
                self.agent._running = True
                task = asyncio.create_task(self.agent._monitor_loop())
                # Wait for the monitor loop to run at least once (up to 1.0 second)
                for _ in range(50):
                    await orig_sleep(0.02)
                    if len(self.bus.sent) >= 1:
                        break
                self.agent._running = False
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        warnings = [m for target, m in self.bus.sent if target == "agent-auditor"]
        self.assertTrue(len(warnings) >= 1)
        self.assertEqual(warnings[0]["type"], "audit.record")
        self.assertEqual(warnings[0]["payload"]["status"], "warning")
        self.assertEqual(warnings[0]["payload"]["monitoring_id"], task_id)

    async def test_status_report(self):
        self.agent.monitored_tasks["t-1"] = {
            "agent_id": "agent-news",
            "start_time": time.time(),
            "timeout": 100.0,
            "status": "running"
        }
        msg = {
            "sender": "test",
            "receiver": "agent-watchdog",
            "correlation_id": "c-w-status",
            "token": "t",
            "type": "specialist.watchdog",
            "payload": {
                "action": "status"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        self.assertIn("t-1", res["monitored_tasks"])


class TestBrainFoundations(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.orig_dir = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        if self.orig_dir not in sys.path:
            sys.path.insert(0, self.orig_dir)
            
        self.bus = MockBus()
        self.token_authority = MockTokenAuthority()

    async def asyncTearDown(self):
        os.chdir(self.orig_dir)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    async def test_feedback_field_in_response(self):
        data_vault = MagicMock()
        news_agent = NewsAgent("agent-news", self.bus, self.token_authority, data_vault)
        
        orig_msg = {
            "sender": "test-sender",
            "receiver": "agent-news",
            "correlation_id": "corr-1",
            "token": "token-1",
            "type": "specialist.news"
        }
        payload = {"status": "success"}
        await news_agent.send_response(orig_msg, payload)
        
        sent_messages = self.bus.sent
        news_sent = [m for target, m in sent_messages if target == "test-sender"]
        self.assertEqual(len(news_sent), 1)
        resp_payload = news_sent[0]["payload"]
        self.assertIn("feedback", resp_payload)
        self.assertEqual(resp_payload["feedback"]["confidence"], 0.5)
        self.assertEqual(resp_payload["feedback"]["notes"], "No feedback provided")

    async def test_wiki_related_agents_written_and_parsed(self):
        from pathlib import Path
        temp_root = Path(self.temp_dir.name)
        with patch("aerovyu.core.wiki_helper.PROJECT_ROOT", temp_root):
            entry = {
                "correlation_id": "c-wiki-1",
                "error_type": "TestException",
                "context": "Something failed.",
                "resolution": "Try rebooting.",
                "validation": "Validated",
                "timestamp": "2026-05-25T12:00:00Z",
                "related_agents": ["agent-news", "agent-watchdog"]
            }
            append_wiki_entry("agent-test", entry)
            
            parsed = parse_all_wikis(["agent-test"])
            self.assertIn("testexception", parsed)
            entries = parsed["testexception"]
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["related_agents"], ["agent-news", "agent-watchdog"])

    async def test_expected_outcome_in_subtask(self):
        fragmenter = TaskFragmenterAgent("agent-fragmenter", self.bus, self.token_authority)
        fragmenter.send_response = AsyncMock()

        msg = {
            "sender": "test",
            "receiver": "agent-fragmenter",
            "correlation_id": "c-frag",
            "token": "t",
            "type": "orchestrator.fragment",
            "payload": {
                "task": "scrape stock data"
            }
        }
        await asyncio.wait_for(fragmenter.process(msg), timeout=5.0)
        fragmenter.send_response.assert_called_once()
        res = fragmenter.send_response.call_args[0][1]
        sub_tasks = res["sub_tasks"]
        self.assertEqual(len(sub_tasks), 2)
        
        self.assertEqual(sub_tasks[0]["expected_outcome"]["type"], "raw_html")
        self.assertEqual(sub_tasks[1]["expected_outcome"]["type"], "clean_text")

    async def test_discrepancy_detected(self):
        aggregator = ContextAggregatorAgent("agent-aggregator", self.bus, self.token_authority)
        aggregator.send_response = AsyncMock()

        msg = {
            "sender": "test",
            "receiver": "agent-aggregator",
            "correlation_id": "c-agg",
            "token": "t",
            "type": "orchestrator.aggregate",
            "payload": {
                "results": [
                    {
                        "status": "success",
                        "content": "some text",
                        "expected_outcome": {"type": "raw_html"},
                        "actual_outcome": {"type": "binary"}
                    }
                ]
            }
        }
        await asyncio.wait_for(aggregator.process(msg), timeout=5.0)
        aggregator.send_response.assert_called_once()
        res = aggregator.send_response.call_args[0][1]
        self.assertIn("discrepancy", res)
        self.assertTrue(res["discrepancy"]["mismatch"])
        self.assertEqual(res["discrepancy"]["expected"]["type"], "raw_html")
