import os
import sys
import shutil
import tempfile
import time
import asyncio
import unittest
import sqlite3
import json
import hashlib
from pathlib import Path
from unittest.mock import MagicMock, AsyncMock, patch

from fastapi.testclient import TestClient

from aerovyu.agents.orchestration.working_memory_agent import WorkingMemoryAgent
from aerovyu.agents.orchestration.wiki_sync_agent import WikiSyncAgent
from aerovyu.agents.orchestration.skills_agent import SkillsAgent
from aerovyu.agents.orchestration.task_fragmenter import TaskFragmenterAgent
from aerovyu.agents.orchestration.context_aggregator import ContextAggregatorAgent
from aerovyu.agents.ui.web_ui_agent import WebUIAgent

from aerovyu.agents.data_intake.web_scraper import WebScraperAgent
from aerovyu.agents.data_intake.context_cleanser import ContextCleanserAgent
from aerovyu.agents.data_intake.translator import TranslatorAgent
from aerovyu.agents.output_docs.doc_factory import DocFactoryAgent
from aerovyu.agents.data_management.database_agent import DatabaseAgent

from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core.encryption import DataVault
from aerovyu.core.wiki_helper import append_wiki_entry, parse_all_wikis

class TestWorkingMemoryAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        
        self.bus = MessageBus()
        self.ta = TokenAuthority(self.path / "private.pem", self.path / "public.pem")
        self.data_vault = DataVault(self.path / "vault.key")
        
        # Lower sweep interval to 0.05 seconds for lightning fast TTL testing
        self.agent = WorkingMemoryAgent(
            "agent-memory",
            self.bus,
            self.ta,
            self.data_vault,
            sweep_interval=0.05
        )
        self.agent_task = asyncio.create_task(self.agent.run())
        
        # Register a mock database agent to listen for archive messages
        await self.bus.register("agent-database", ["storage.database"])
        self.db_queue = await self.bus.get_queue("agent-database")
        
        # Register client
        await self.bus.register("client", ["orchestrator.memory"])
        self.client_queue = await self.bus.get_queue("client")
        
        await asyncio.sleep(0.1)

    async def asyncTearDown(self):
        self.agent_task.cancel()
        await asyncio.gather(self.agent_task, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_write_read(self):
        token = self.ta.create_token("client", ["orchestrator.memory"])
        
        # 1. Write
        write_msg = {
            "sender": "client",
            "receiver": "agent-memory",
            "correlation_id": "c-mem-1",
            "token": token,
            "type": "orchestrator.memory",
            "payload": {
                "action": "write",
                "session_id": "sess-abc",
                "data": {"user_profile": "premium", "query_count": 5}
            }
        }
        await self.bus.send_message("agent-memory", write_msg)
        resp = await asyncio.wait_for(self.client_queue.get(), timeout=2.0)
        self.assertEqual(resp.payload["status"], "written")
        
        # 2. Read
        read_msg = {
            "sender": "client",
            "receiver": "agent-memory",
            "correlation_id": "c-mem-2",
            "token": token,
            "type": "orchestrator.memory",
            "payload": {
                "action": "read",
                "session_id": "sess-abc"
            }
        }
        await self.bus.send_message("agent-memory", read_msg)
        resp_read = await asyncio.wait_for(self.client_queue.get(), timeout=2.0)
        self.assertEqual(resp_read.payload["status"], "success")
        self.assertEqual(resp_read.payload["data"]["user_profile"], "premium")

    async def test_ttl_expiry(self):
        token = self.ta.create_token("client", ["orchestrator.memory"])
        
        # Write with a very short TTL (0.1 seconds)
        write_msg = {
            "sender": "client",
            "receiver": "agent-memory",
            "correlation_id": "c-mem-ttl",
            "token": token,
            "type": "orchestrator.memory",
            "payload": {
                "action": "write",
                "session_id": "sess-short",
                "data": {"temp_key": "will_expire"},
                "ttl": 0.1
            }
        }
        await self.bus.send_message("agent-memory", write_msg)
        await asyncio.wait_for(self.client_queue.get(), timeout=2.0)
        
        # Wait for TTL expiry and background sweep loop
        await asyncio.sleep(0.3)
        
        # Check if record is purged
        read_msg = {
            "sender": "client",
            "receiver": "agent-memory",
            "correlation_id": "c-mem-read",
            "token": token,
            "type": "orchestrator.memory",
            "payload": {
                "action": "read",
                "session_id": "sess-short"
            }
        }
        await self.bus.send_message("agent-memory", read_msg)
        resp_read = await asyncio.wait_for(self.client_queue.get(), timeout=2.0)
        self.assertEqual(resp_read.payload["data"], {})

    async def test_archive_on_expiry(self):
        token = self.ta.create_token("client", ["orchestrator.memory"])
        
        # Write short TTL data
        write_msg = {
            "sender": "client",
            "receiver": "agent-memory",
            "correlation_id": "c-mem-arch",
            "token": token,
            "type": "orchestrator.memory",
            "payload": {
                "action": "write",
                "session_id": "sess-archived",
                "data": {"confidential": "archive_me"},
                "ttl": 0.1
            }
        }
        await self.bus.send_message("agent-memory", write_msg)
        await asyncio.wait_for(self.client_queue.get(), timeout=2.0)
        
        # Wait for background archiver and capture store event on db_queue
        db_msg = await asyncio.wait_for(self.db_queue.get(), timeout=5.0)
        db_payload = db_msg.payload
        
        self.assertEqual(db_payload["action"], "store")
        self.assertEqual(db_payload["source"], "working_memory")
        self.assertEqual(db_payload["upload_session_id"], "sess-archived")
        self.assertTrue(os.path.exists(db_payload["vault_path"]))
        
        # Clean up created archive file
        try:
            os.unlink(db_payload["vault_path"])
        except Exception:
            pass


class TestWikiSyncAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.orig_dir = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        if self.orig_dir not in sys.path:
            sys.path.insert(0, self.orig_dir)
            
        self.path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.ta = TokenAuthority(self.path / "private.pem", self.path / "public.pem")
        
        self.agent = WikiSyncAgent(
            "agent-wiki-sync",
            self.bus,
            self.ta,
            db_path=str(self.path / "wiki_sync_test.db"),
            sync_interval=3600.0
        )
        self.agent_task = asyncio.create_task(self.agent.run())
        
        # Register a mock target agent
        await self.bus.register("agent-news", ["wiki.insight"])
        self.news_queue = await self.bus.get_queue("agent-news")
        
        await asyncio.sleep(0.1)

    async def asyncTearDown(self):
        self.agent_task.cancel()
        await asyncio.gather(self.agent_task, return_exceptions=True)
        os.chdir(self.orig_dir)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    async def test_new_entry_pushed_and_duplicate_skipped(self):
        # Create a mock wiki directory structure in our temp directory
        with patch("aerovyu.core.wiki_helper.PROJECT_ROOT", self.path), \
             patch("aerovyu.agents.orchestration.wiki_sync_agent.PROJECT_ROOT", self.path):
            entry = {
                "correlation_id": "c-wiki-sync-1",
                "error_type": "ConnectionTimeout",
                "context": "Connection timed out during feed scrape.",
                "resolution": "Retry with a proxy connection.",
                "validation": "Validated",
                "timestamp": "2026-05-25T12:00:00Z",
                "related_agents": ["agent-news"]
            }
            append_wiki_entry("agent-scraper", entry)
            
            # 1. First sync - push entry
            await self.agent.sync_now()
            
            insight_msg = await asyncio.wait_for(self.news_queue.get(), timeout=2.0)
            self.assertEqual(insight_msg.type, "wiki.insight")
            self.assertEqual(insight_msg.payload["insight"], "Retry with a proxy connection.")
            self.assertEqual(insight_msg.payload["error_type"], "ConnectionTimeout")
            
            # 2. Duplicate sync - verify skipped (no new message is enqueued)
            await self.agent.sync_now()
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(self.news_queue.get(), timeout=0.5)


class TestSkillsAgentFeedback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        
        self.bus = MessageBus()
        self.ta = TokenAuthority(self.path / "private.pem", self.path / "public.pem")
        self.worker = AsyncMock()
        
        # Override skills directory to the real project skills folder so it loads successfully
        real_skills_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "skills"))
        
        self.agent = SkillsAgent(
            "agent-skills",
            self.bus,
            self.ta,
            self.worker,
            skills_dir=real_skills_dir,
            feedback_db_path=str(self.path / "feedback_test.db")
        )
        self.agent_task = asyncio.create_task(self.agent.run())
        
        # Register client
        await self.bus.register("client", ["orchestrator.skills"])
        self.client_queue = await self.bus.get_queue("client")
        
        await asyncio.sleep(0.1)

    async def asyncTearDown(self):
        self.agent_task.cancel()
        await asyncio.gather(self.agent_task, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_feedback_recorded_and_deprioritized(self):
        token = self.ta.create_token("client", ["orchestrator.skills"])
        
        # 1. Record 10 feedback entries with extremely poor performance for 'web_scraper' skill
        for i in range(10):
            feedback_msg = {
                "sender": "client",
                "receiver": "agent-skills",
                "correlation_id": f"c-feed-{i}",
                "token": token,
                "type": "orchestrator.skills",
                "payload": {
                    "action": "feedback",
                    "task_id": f"task-{i}",
                    "skills_used": ["rate_limiter"],
                    "confidence_score": 0.2, # poor performance
                    "discrepancy": True # poor performance
                }
            }
            await self.bus.send_message("agent-skills", feedback_msg)
            resp = await asyncio.wait_for(self.client_queue.get(), timeout=2.0)
            self.assertEqual(resp.payload["status"], "feedback_recorded")
            
        # Verify rate_limiter skill got deprioritized
        self.assertIn("rate_limiter", self.agent.deprioritized_skills)


class TestFullPipeline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.orig_dir = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        if self.orig_dir not in sys.path:
            sys.path.insert(0, self.orig_dir)
            
        self.path = Path(self.temp_dir.name)
        self.bus = MessageBus()
        self.ta = TokenAuthority(self.path / "private.pem", self.path / "public.pem")
        self.data_vault = DataVault(self.path / "vault.key")
        self.worker = AsyncMock()
        self.worker._offline = False
        
        # Instantiate and run all 7 pipeline agents
        self.tasks = []
        
        # 1. TaskFragmenter
        self.fragmenter = TaskFragmenterAgent("agent-task-fragmenter", self.bus, self.ta)
        self.tasks.append(asyncio.create_task(self.fragmenter.run()))
        
        # 2. SkillsAgent
        real_skills_dir = os.path.abspath(os.path.join(self.orig_dir, "skills"))
        self.skills = SkillsAgent("agent-skills", self.bus, self.ta, self.worker, skills_dir=real_skills_dir, feedback_db_path="data/skills_feedback.db")
        self.tasks.append(asyncio.create_task(self.skills.run()))
        
        # 3. WebScraper
        self.scraper = WebScraperAgent("agent-scraper", self.bus, self.ta)
        # Mock actual HTTP scrape
        self.scraper._fetch_url = AsyncMock(return_value="<html><body>Mock Scraping Page Content</body></html>")
        self.tasks.append(asyncio.create_task(self.scraper.run()))
        
        # 4. ContextCleanser
        self.cleanser = ContextCleanserAgent("agent-cleanser", self.bus, self.ta)
        self.tasks.append(asyncio.create_task(self.cleanser.run()))
        
        # 5. Translator
        self.translator = TranslatorAgent("agent-translator", self.bus, self.ta, ollama_worker=self.worker)
        # Mock translate LLM response
        self.worker.enqueue.return_value = {"content": "అనువదించబడిన నమూనా నివేదిక వచనం."}
        self.tasks.append(asyncio.create_task(self.translator.run()))
        
        # 6. DocFactory
        self.doc_factory = DocFactoryAgent("agent-doc-factory", self.bus, self.ta)
        self.tasks.append(asyncio.create_task(self.doc_factory.run()))
        
        # 7. DatabaseAgent
        self.db_agent = DatabaseAgent("agent-database", self.bus, self.ta, self.data_vault)
        self.tasks.append(asyncio.create_task(self.db_agent.run()))
        
        # 8. ContextAggregator
        self.aggregator = ContextAggregatorAgent("agent-aggregator", self.bus, self.ta)
        self.tasks.append(asyncio.create_task(self.aggregator.run()))
        
        # 9. WebUIAgent
        self.web_ui = WebUIAgent("agent-web-ui", self.bus, self.ta, self.data_vault, self.worker)
        # We don't start the FastAPI uvicorn block here to avoid port conflicts, 
        # but we use TestClient which mounts the app synchronously.
        self.client = TestClient(self.web_ui.app)

        await asyncio.sleep(0.3)

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        
        os.chdir(self.orig_dir)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    @patch("urllib.request.urlopen")
    async def test_end_to_end_pipeline(self, mock_urlopen):
        # Configure urllib mock response
        mock_response = MagicMock()
        mock_response.getcode.return_value = 200
        mock_response.read.return_value = b"<html><body>Mock Scraping Page Content</body></html>"
        mock_response.info.return_value = {"Content-Type": "text/html"}
        mock_urlopen.return_value.__enter__.return_value = mock_response

        user_msg = "Scrape example.com, translate the content to Telugu, and assemble a report."
        corr_id = "c-web-ui-test"
        sess_id = "sess-test"
        
        # Call the pipeline generator directly to yield execution back to the event loop
        events = []
        async for sse_event in self.web_ui._run_pipeline_stream(user_msg, corr_id, sess_id):
            if sse_event.startswith("data: "):
                event_data = json.loads(sse_event[6:].strip())
                events.append(event_data)
                
        # 3. Verify final execution and data outcome tagging
        statuses = [e["status"] for e in events]
        self.assertIn("done", statuses)
        
        done_event = [e for e in events if e["status"] == "done"][0]
        result_text = done_event["result"]
        
        # Check that the final response contains Telugu translated content
        self.assertIn("అనువదించబడిన నమూనా నివేదిక వచనం.", result_text)
        
        # Verify no agent crashed and execution completed successfully
        self.assertFalse(done_event["mismatch"])


if __name__ == "__main__":
    unittest.main()
