import asyncio
import json
import os
import shutil
import tempfile
import unittest
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority

from aerovyu.agents.engineering_code.coder_agent import CoderAgent
from aerovyu.agents.engineering_code.architecture_coder import ArchitectureCoder
from aerovyu.agents.engineering_code.minifier import Minifier
from aerovyu.agents.engineering_code.qa_editor import QAEditor
from aerovyu.agents.engineering_code.frontend_advisor import FrontendAdvisor


def _make_bus_and_ta(tmp_path: Path):
    bus = MessageBus()
    ta = TokenAuthority(tmp_path / "private.pem", tmp_path / "public.pem")
    return bus, ta


class TestCoderAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.mock_worker = MagicMock()
        self.agent = CoderAgent("coder-agent", self.bus, self.ta, self.mock_worker)
        await self.bus.register("coder-agent", ["engineering.code"])
        await self.bus.register("test", ["engineering.code"])
        await self.bus.register("agent-auditor", ["compliance.code_review"])
        self.created_files = []

    async def asyncTearDown(self):
        self.temp_dir.cleanup()
        for f in self.created_files:
            try:
                p = Path(f)
                if p.exists():
                    p.unlink()
            except Exception:
                pass
        # Clean up leftover test files in staging/
        for f in Path("staging").glob("*"):
            if f.is_file() and ("test_temp" in f.name or "temp" in f.name or "test_dup" in f.name):
                try:
                    f.unlink()
                except Exception:
                    pass

    async def test_successful_generation(self):
        fut_worker = asyncio.get_running_loop().create_future()
        fut_worker.set_result({"content": "def test_temp_func(x):\n    return x + 1\n"})
        self.mock_worker.enqueue = MagicMock(return_value=fut_worker)

        msg = {
            "sender": "test",
            "receiver": "coder-agent",
            "correlation_id": "corr-1",
            "token": "t",
            "type": "engineering.code",
            "payload": {
                "task": "Write a function test_temp_func",
                "file_name": "test_temp_func.py",
                "overwrite": True
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 3.0)
        self.assertEqual(res["payload"]["status"], "success")
        self.assertEqual(res["payload"]["file_name"], "test_temp_func.py")
        self.assertTrue(res["payload"]["test_passed"])
        
        # Verify file exists
        p = Path("staging/test_temp_func.py")
        self.assertTrue(p.exists())
        self.created_files.append(p)

    async def test_syntax_errors_rejected(self):
        fut_worker = asyncio.get_running_loop().create_future()
        # Invalid syntax in python
        fut_worker.set_result({"content": "def test_temp_bad(x): return x + * 1\n"})
        self.mock_worker.enqueue = MagicMock(return_value=fut_worker)

        msg = {
            "sender": "test",
            "receiver": "coder-agent",
            "correlation_id": "corr-2",
            "token": "t",
            "type": "engineering.code",
            "payload": {
                "task": "Write a broken function",
                "file_name": "test_temp_bad.py",
                "overwrite": True
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "error")
        self.assertIn("syntax errors", res["payload"]["error"])

    async def test_line_truncation(self):
        lines = [f"# Line {i}" for i in range(502)]
        lines.append("def test_temp_trunc():")
        lines.append("    return 1")
        content = "\n".join(lines)

        fut_worker = asyncio.get_running_loop().create_future()
        fut_worker.set_result({"content": content})
        self.mock_worker.enqueue = MagicMock(return_value=fut_worker)

        msg = {
            "sender": "test",
            "receiver": "coder-agent",
            "correlation_id": "corr-3",
            "token": "t",
            "type": "engineering.code",
            "payload": {
                "task": "Write a very long file",
                "file_name": "test_temp_trunc.py",
                "overwrite": True
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 3.0)
        self.assertEqual(res["payload"]["status"], "success")
        p = Path("staging/test_temp_trunc.py")
        self.assertTrue(p.exists())
        self.created_files.append(p)

        file_content = p.read_text()
        self.assertIn("[TRUNCATED]", file_content)
        self.assertEqual(len(file_content.splitlines()), 501)

    async def test_duplicate_timestamping(self):
        # Create the file beforehand
        p = Path("staging/test_temp_dup.py")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("def test_temp_dup(): pass")
        self.created_files.append(p)

        fut_worker = asyncio.get_running_loop().create_future()
        fut_worker.set_result({"content": "def test_temp_dup():\n    return 2\n"})
        self.mock_worker.enqueue = MagicMock(return_value=fut_worker)

        msg = {
            "sender": "test",
            "receiver": "coder-agent",
            "correlation_id": "corr-4",
            "token": "t",
            "type": "engineering.code",
            "payload": {
                "task": "Write test_temp_dup",
                "file_name": "test_temp_dup.py",
                "overwrite": False
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 3.0)
        self.assertEqual(res["payload"]["status"], "success")
        new_name = res["payload"]["file_name"]
        self.assertNotEqual(new_name, "test_temp_dup.py")
        self.assertTrue(new_name.startswith("test_temp_dup_"))
        
        new_path = Path("staging") / new_name
        self.assertTrue(new_path.exists())
        self.created_files.append(new_path)

    async def test_7_day_cleanup(self):
        p_old = Path("staging/test_temp_old.py")
        p_old.parent.mkdir(parents=True, exist_ok=True)
        p_old.write_text("# Old file")
        
        # Reset last_cleanup throttle so cleanup is forced to run
        throttle_file = Path("staging/.last_cleanup")
        if throttle_file.exists():
            try:
                throttle_file.unlink()
            except Exception:
                pass

        # Set modification time to 8 days ago
        old_time = time.time() - 8 * 86400
        os.utime(p_old, (old_time, old_time))
        
        # Re-instantiating agent triggers cleanup
        agent2 = CoderAgent("coder-agent-2", self.bus, self.ta, self.mock_worker)
        self.assertFalse(p_old.exists())

    async def test_cleanup_throttle(self):
        staging_dir = Path("staging")
        staging_dir.mkdir(parents=True, exist_ok=True)
        throttle_file = staging_dir / ".last_cleanup"
        
        throttle_file.write_text(str(time.time()), encoding="utf-8")
        
        p_old = staging_dir / "test_throttle_old.py"
        p_old.write_text("# Old file")
        old_time = time.time() - 8 * 86400
        os.utime(p_old, (old_time, old_time))
        self.created_files.append(p_old)
        
        agent = CoderAgent("coder-agent-throttle", self.bus, self.ta, self.mock_worker)
        self.assertTrue(p_old.exists(), "Cleanup should be skipped (throttled)")
        
        throttle_file.write_text(str(time.time() - 3601), encoding="utf-8")
        agent_run = CoderAgent("coder-agent-throttle-2", self.bus, self.ta, self.mock_worker)
        self.assertFalse(p_old.exists(), "Cleanup should run when throttle is expired")


class TestArchitectureCoder(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.mock_worker = MagicMock()
        self.agent = ArchitectureCoder("architect-agent", self.bus, self.ta, self.mock_worker)
        await self.bus.register("architect-agent", ["engineering.architect"])
        await self.bus.register("test", ["engineering.architect"])
        await self.bus.register("agent-auditor", ["compliance.code_review"])
        self.created_files = []

    async def asyncTearDown(self):
        self.temp_dir.cleanup()
        for f in self.created_files:
            try:
                p = Path(f)
                if p.exists():
                    p.unlink()
            except Exception:
                pass
        # Clean up staging/test_temp_agent.py
        for f in Path("staging").glob("*"):
            if f.is_file() and ("test_temp_agent" in f.name or "temp_agent" in f.name):
                try:
                    f.unlink()
                except Exception:
                    pass

    async def test_boilerplate_generation_and_import(self):
        fut_worker = asyncio.get_running_loop().create_future()
        fut_worker.set_result({"content": "logger.info('Processing logic')\nawait self.send_response(message, {'ok': True})\n"})
        self.mock_worker.enqueue = MagicMock(return_value=fut_worker)

        msg = {
            "sender": "test",
            "receiver": "architect-agent",
            "correlation_id": "corr-arch-1",
            "token": "t",
            "type": "engineering.architect",
            "payload": {
                "brief": "Write a simple logger agent",
                "agent_name": "test_temp_agent",
                "capability": "custom.logger"
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 20.0)
        self.assertEqual(res["payload"]["status"], "success", msg=f"Payload error: {res['payload']}")
        agent_file = res["payload"]["agent_file"]
        self.assertEqual(agent_file, "staging/test_temp_agent.py")
        
        p = Path(agent_file)
        self.assertTrue(p.exists())
        self.created_files.append(p)
        
        # Verify it includes CircuitBreaker
        content = p.read_text()
        self.assertIn("CircuitBreaker", content)
        self.assertIn("super().__init__(agent_id, [\"custom.logger\"], bus, token_authority, wiki_index)", content)

    async def test_capability_collision_rejected(self):
        # Register capability "custom.logger" beforehand
        await self.bus.register("another-agent", ["custom.logger"])

        msg = {
            "sender": "test",
            "receiver": "architect-agent",
            "correlation_id": "corr-arch-2",
            "token": "t",
            "type": "engineering.architect",
            "payload": {
                "brief": "Write a colliding agent",
                "agent_name": "test_temp_agent_coll",
                "capability": "custom.logger"
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "error")
        self.assertIn("Capability collision", res["payload"]["error"])

    async def test_template_curly_brace_retry(self):
        fut_worker1 = asyncio.get_running_loop().create_future()
        fut_worker1.set_result({"content": "def broken():\n    return {unmatched_brace\n"})
        
        fut_worker2 = asyncio.get_running_loop().create_future()
        fut_worker2.set_result({"content": "logger.info('Polished retry logic')\n"})
        
        self.mock_worker.enqueue = MagicMock(side_effect=[fut_worker1, fut_worker2])
        
        msg = {
            "sender": "test",
            "receiver": "architect-agent",
            "correlation_id": "corr-arch-retry",
            "token": "t",
            "type": "engineering.architect",
            "payload": {
                "brief": "Write a curly-brace agent",
                "agent_name": "test_retry_agent",
                "capability": "custom.retry"
            }
        }
        
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message
        
        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 4.0)
        self.assertEqual(res["payload"]["status"], "success")
        agent_file = Path(res["payload"]["agent_file"])
        self.assertTrue(agent_file.exists())
        self.created_files.append(agent_file)
        
        self.assertEqual(self.mock_worker.enqueue.call_count, 2)
        args1, kwargs1 = self.mock_worker.enqueue.call_args_list[0]
        args2, kwargs2 = self.mock_worker.enqueue.call_args_list[1]
        self.assertIn("Do not use curly braces in your response", args2[0])


class TestMinifier(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.agent = Minifier("minifier-agent", self.bus, self.ta)
        await self.bus.register("minifier-agent", ["engineering.minify"])
        await self.bus.register("test", ["engineering.minify"])
        self.created_files = []

    async def asyncTearDown(self):
        self.temp_dir.cleanup()
        for f in self.created_files:
            try:
                p = Path(f)
                if p.exists():
                    p.unlink()
            except Exception:
                pass
        # Clean up test_temp_min
        for f in Path("staging").glob("*"):
            if f.is_file() and ("test_temp_min" in f.name or "temp_min" in f.name):
                try:
                    f.unlink()
                except Exception:
                    pass

    async def test_minification_success(self):
        p = Path("staging/test_temp_min.py")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            "# SPDX-License-Identifier: MIT\n"
            "# A comment to be removed\n"
            "\n"
            "def add(a, b):\n"
            "    # Another comment\n"
            "    return a + b\n"
        )
        self.created_files.append(p)

        msg = {
            "sender": "test",
            "receiver": "minifier-agent",
            "correlation_id": "corr-min-1",
            "token": "t",
            "type": "engineering.minify",
            "payload": {
                "staging_file": str(p)
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 4.0)
        self.assertEqual(res["payload"]["status"], "success")
        min_file = res["payload"]["minified_file"]
        self.assertTrue(min_file.endswith("test_temp_min.min.py"))
        
        p_min = Path(min_file)
        self.assertTrue(p_min.exists())
        self.created_files.append(p_min)
        
        min_content = p_min.read_text()
        self.assertIn("# SPDX-License-Identifier: MIT", min_content)
        self.assertNotIn("Another comment", min_content)
        self.assertLess(res["payload"]["minified_size"], res["payload"]["original_size"])

    async def test_invalid_minification_fallback(self):
        p = Path("staging/test_temp_min_bad.py")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("def add(a, b):\n    return a + b\n")
        self.created_files.append(p)

        msg = {
            "sender": "test",
            "receiver": "minifier-agent",
            "correlation_id": "corr-min-2",
            "token": "t",
            "type": "engineering.minify",
            "payload": {
                "staging_file": str(p)
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        # Mock subprocess.run to return non-zero returncode to simulate import failure
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.stderr = "ImportError: broken import simulation"
        
        with patch("subprocess.run", return_value=mock_proc):
            await self.agent.process(msg)
            res = await asyncio.wait_for(fut, 2.0)
            
        self.assertEqual(res["payload"]["status"], "error")
        self.assertIn("Minification broke imports", res["payload"]["error"])
        
        # Verify minified file was deleted
        p_min = Path("staging/test_temp_min_bad.min.py")
        self.assertFalse(p_min.exists())

    async def test_minifier_skips_cross_staging_import_test(self):
        p = Path("staging/test_temp_min_cross.py")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("from .other_staging import helper\n\ndef add(a, b):\n    return a + b\n")
        self.created_files.append(p)
        
        msg = {
            "sender": "test",
            "receiver": "minifier-agent",
            "correlation_id": "corr-min-cross",
            "token": "t",
            "type": "engineering.minify",
            "payload": {
                "staging_file": str(p)
            }
        }
        
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message
        
        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 4.0)
        self.assertEqual(res["payload"]["status"], "success")
        self.assertTrue(res["payload"].get("import_test_skipped"))
        min_file = Path(res["payload"]["minified_file"])
        self.assertTrue(min_file.exists())
        self.created_files.append(min_file)


class TestQAEditor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.mock_worker = MagicMock()
        self.agent = QAEditor("qa-agent", self.bus, self.ta, self.mock_worker)
        await self.bus.register("qa-agent", ["engineering.qa"])
        await self.bus.register("test", ["engineering.qa"])
        self.created_files = []

    async def asyncTearDown(self):
        self.temp_dir.cleanup()
        for f in self.created_files:
            try:
                p = Path(f)
                if p.exists():
                    p.unlink()
            except Exception:
                pass
        # Clean up output/ folder of any test_temp files we created
        if Path("output").exists():
            for f in Path("output").glob("*"):
                if f.is_file() and ("test_qa" in f.name or "corr-qa" in f.name):
                    try:
                        f.unlink()
                    except Exception:
                        pass

    async def test_missing_headers_rejected(self):
        p = Path(self.path / "draft_bad_headers.md")
        p.write_text("This draft is completely lacking any of the required section headers.")
        self.created_files.append(p)

        msg = {
            "sender": "test",
            "receiver": "qa-agent",
            "correlation_id": "corr-qa-1",
            "token": "t",
            "type": "engineering.qa",
            "payload": {
                "correlation_id": "corr-qa-1",
                "draft_path": str(p),
                "revision_count": 0
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "reject")
        self.assertIn("Missing required sections", res["payload"]["error"])

    async def test_line_width_exceeded(self):
        p = Path(self.path / "draft_long_line.md")
        p.write_text(
            "# Summary\n"
            "# Risks\n"
            "# References\n"
            "This line is extremely long, way more than eighty characters. It is definitely going to exceed the line width limit which we set at eighty characters in the QAEditor agent.\n"
        )
        self.created_files.append(p)

        msg = {
            "sender": "test",
            "receiver": "qa-agent",
            "correlation_id": "corr-qa-2",
            "token": "t",
            "type": "engineering.qa",
            "payload": {
                "correlation_id": "corr-qa-2",
                "draft_path": str(p),
                "revision_count": 0
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "reject")
        self.assertIn("Line length exceeds 80 characters", res["payload"]["error"])

    async def test_prohibited_keywords(self):
        p = Path(self.path / "draft_prohibited.md")
        p.write_text(
            "# Summary\n"
            "# Risks\n"
            "# References\n"
            "Our solution is perfect and guaranteed to work.\n"
        )
        self.created_files.append(p)

        msg = {
            "sender": "test",
            "receiver": "qa-agent",
            "correlation_id": "corr-qa-3",
            "token": "t",
            "type": "engineering.qa",
            "payload": {
                "correlation_id": "corr-qa-3",
                "draft_path": str(p),
                "revision_count": 0
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "reject")
        self.assertIn("Prohibited keywords found", res["payload"]["error"])

    async def test_revision_limitations(self):
        p = Path(self.path / "draft_revisions.md")
        p.write_text(
            "# Summary\n"
            "# Risks\n"
            "# References\n"
            "This draft is safe.\n"
        )
        self.created_files.append(p)

        msg = {
            "sender": "test",
            "receiver": "qa-agent",
            "correlation_id": "corr-qa-4",
            "token": "t",
            "type": "engineering.qa",
            "payload": {
                "correlation_id": "corr-qa-4",
                "draft_path": str(p),
                "revision_count": 3
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "reject")
        self.assertIn("Max revisions reached", res["payload"]["error"])

    async def test_force_approve_override(self):
        msg = {
            "sender": "test",
            "receiver": "qa-agent",
            "correlation_id": "corr-qa-5",
            "token": "t",
            "type": "engineering.qa",
            "payload": {
                "correlation_id": "corr-qa-5",
                "draft_path": "any_path.md",
                "revision_count": 5,
                "force_approve": True
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "approved")
        self.assertEqual(res["payload"]["method"], "force_approve")

    async def test_llm_polish_success(self):
        p = Path(self.path / "draft_ok.md")
        p.write_text(
            "# Summary\n"
            "# Risks\n"
            "# References\n"
            "This is a correct draft document.\n"
        )
        self.created_files.append(p)

        fut_worker = asyncio.get_running_loop().create_future()
        fut_worker.set_result({"content": "# Summary\n# Risks\n# References\nPolished draft document."})
        self.mock_worker.enqueue = MagicMock(return_value=fut_worker)

        msg = {
            "sender": "test",
            "receiver": "qa-agent",
            "correlation_id": "corr-qa-6",
            "token": "t",
            "type": "engineering.qa",
            "payload": {
                "correlation_id": "test_qa_corr_6",
                "draft_path": str(p),
                "revision_count": 1
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "success")
        self.assertEqual(res["payload"]["revision_count"], 2)
        revised_path = Path(res["payload"]["revised_path"])
        self.assertTrue(revised_path.exists())
        self.assertEqual(revised_path.read_text(), "# Summary\n# Risks\n# References\nPolished draft document.")
        # Cleanup
        try:
            revised_path.unlink()
        except Exception:
            pass

    async def test_qa_keywords_case_insensitive(self):
        p = Path(self.path / "draft_case_prohibited.md")
        p.write_text(
            "# Summary\n"
            "# Risks\n"
            "# References\n"
            "Our solution is GUARANTEED to work and is REVOLUTIONARY.\n"
        )
        self.created_files.append(p)

        msg = {
            "sender": "test",
            "receiver": "qa-agent",
            "correlation_id": "corr-qa-case",
            "token": "t",
            "type": "engineering.qa",
            "payload": {
                "correlation_id": "corr-qa-case",
                "draft_path": str(p),
                "revision_count": 0
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "reject")
        self.assertIn("Prohibited keywords found", res["payload"]["error"])

    async def test_coder_to_qa_pipeline(self):
        coder_worker = MagicMock()
        fut_coder = asyncio.get_running_loop().create_future()
        fut_coder.set_result({"content": "# Summary\n# Risks\n# References\nimport os\ndef test_pipe(x):\n    return x\n"})
        coder_worker.enqueue = MagicMock(return_value=fut_coder)
        
        coder_agent = CoderAgent("coder-pipeline", self.bus, self.ta, coder_worker)
        await self.bus.register("coder-pipeline", ["engineering.code"])
        
        msg_coder = {
            "sender": "test",
            "receiver": "coder-pipeline",
            "correlation_id": "corr-pipe",
            "token": "t",
            "type": "engineering.code",
            "payload": {
                "task": "Write test_pipe with QA headers",
                "file_name": "test_pipe.py",
                "overwrite": True
            }
        }
        
        fut1 = asyncio.get_running_loop().create_future()
        async def mock_send_message_coder(receiver, response):
            if receiver == "test":
                fut1.set_result(response)
        self.bus.send_message = mock_send_message_coder
        
        await coder_agent.process(msg_coder)
        res_coder = await asyncio.wait_for(fut1, 3.0)
        self.assertEqual(res_coder["payload"]["status"], "success")
        file_path = res_coder["payload"]["staging_path"]
        self.assertTrue(Path(file_path).exists())
        self.created_files.append(Path(file_path))
        
        qa_worker = MagicMock()
        fut_qa = asyncio.get_running_loop().create_future()
        fut_qa.set_result({"content": "# Summary\n# Risks\n# References\nPolished pipeline file."})
        qa_worker.enqueue = MagicMock(return_value=fut_qa)
        
        qa_agent = QAEditor("qa-pipeline", self.bus, self.ta, qa_worker)
        await self.bus.register("qa-pipeline", ["engineering.qa"])
        
        msg_qa = {
            "sender": "test",
            "receiver": "qa-pipeline",
            "correlation_id": "corr-pipe-qa",
            "token": "t",
            "type": "engineering.qa",
            "payload": {
                "correlation_id": "corr-pipe-qa",
                "draft_path": file_path,
                "revision_count": 0
            }
        }
        
        fut2 = asyncio.get_running_loop().create_future()
        async def mock_send_message_qa(receiver, response):
            if receiver == "test":
                fut2.set_result(response)
        self.bus.send_message = mock_send_message_qa
        
        await qa_agent.process(msg_qa)
        res_qa = await asyncio.wait_for(fut2, 3.0)
        self.assertIn(res_qa["payload"]["status"], ["success", "reject"])


class TestFrontendAdvisor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.mock_worker = MagicMock()
        self.agent = FrontendAdvisor("frontend-agent", self.bus, self.ta, self.mock_worker)
        await self.bus.register("frontend-agent", ["engineering.frontend"])
        await self.bus.register("test", ["engineering.frontend"])

    async def asyncTearDown(self):
        self.temp_dir.cleanup()

    async def test_disclaimer_auto_append(self):
        fut_worker = asyncio.get_running_loop().create_future()
        fut_worker.set_result({"content": "Use CSS flexbox for center alignment."})
        self.mock_worker.enqueue = MagicMock(return_value=fut_worker)

        msg = {
            "sender": "test",
            "receiver": "frontend-agent",
            "correlation_id": "corr-fe-1",
            "token": "t",
            "type": "engineering.frontend",
            "payload": {
                "query": "How to align center?"
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "success")
        advice = res["payload"]["advice"]
        self.assertIn("Use CSS flexbox for center alignment.", advice)
        self.assertIn("⚠️ This is AI-generated code. Review for security before deploying. Do not use inline JavaScript for authentication.", advice)

    async def test_screenshot_context_pass(self):
        fut_worker = asyncio.get_running_loop().create_future()
        fut_worker.set_result({"content": "Advice with disclaimer included.\n\n⚠️ This is AI-generated code. Review for security before deploying. Do not use inline JavaScript for authentication."})
        self.mock_worker.enqueue = MagicMock(return_value=fut_worker)

        msg = {
            "sender": "test",
            "receiver": "frontend-agent",
            "correlation_id": "corr-fe-2",
            "token": "t",
            "type": "engineering.frontend",
            "payload": {
                "query": "Improve my button",
                "screenshot_description": "A submit button with red background"
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "success")
        
        self.mock_worker.enqueue.assert_called_once()
        args, kwargs = self.mock_worker.enqueue.call_args
        self.assertIn("[Screenshot context: A submit button with red background]", args[1])
        self.assertIn("Improve my button", args[1])

    async def test_frontend_advisor_empty_response(self):
        fut_worker = asyncio.get_running_loop().create_future()
        fut_worker.set_result({"content": "  "}) # Empty/whitespace response
        self.mock_worker.enqueue = MagicMock(return_value=fut_worker)

        msg = {
            "sender": "test",
            "receiver": "frontend-agent",
            "correlation_id": "corr-fe-empty",
            "token": "t",
            "type": "engineering.frontend",
            "payload": {
                "query": "How to center a div?"
            }
        }

        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 2.0)
        self.assertEqual(res["payload"]["status"], "error")
        self.assertIn("LLM returned empty response", res["payload"]["error"])
