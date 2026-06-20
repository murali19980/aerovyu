import asyncio
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core import file_lock

from aerovyu.agents.output_docs.doc_factory import DocFactoryAgent
from aerovyu.agents.output_docs.multi_format_exporter import MultiFormatExporterAgent, ExportSanitisationError


def _make_bus_and_ta(tmp_path: Path):
    bus = MessageBus()
    ta = TokenAuthority(tmp_path / "private.pem", tmp_path / "public.pem")
    return bus, ta


class TestDocFactory(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.agent = DocFactoryAgent("doc-factory-agent", self.bus, self.ta)
        await self.bus.register("doc-factory-agent", ["output.doc_factory"])
        await self.bus.register("test", ["output.doc_factory"])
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
        # Clean up output directory files created during tests
        if Path("output").exists():
            for f in Path("output").glob("*"):
                if f.is_file() and ("test" in f.name or "corr" in f.name):
                    try:
                        f.unlink()
                    except Exception:
                        pass

    async def test_fragment_storage(self):
        msg = {
            "sender": "test",
            "receiver": "doc-factory-agent",
            "correlation_id": "corr-1",
            "token": "t",
            "type": "output.doc_factory",
            "payload": {
                "correlation_id": "corr-1",
                "fragment_type": "Summary",
                "content": "Valid Content text."
            }
        }
        await self.agent.process(msg)
        self.assertIn("corr-1", self.agent.drafts)
        self.assertEqual(len(self.agent.drafts["corr-1"]["fragments"]), 1)
        self.assertIn("Summary", self.agent.drafts["corr-1"]["collected_sections"])

    async def test_finalize_missing_sections(self):
        msg = {
            "sender": "test",
            "receiver": "doc-factory-agent",
            "correlation_id": "corr-2",
            "token": "t",
            "type": "output.doc_factory",
            "payload": {
                "correlation_id": "corr-2",
                "fragment_type": "Summary",
                "content": "Only Summary fragment.",
                "finalize": True
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "incomplete")
        self.assertIn("Risks", res["payload"]["missing_sections"])
        self.assertIn("References", res["payload"]["missing_sections"])

    async def test_finalize_success(self):
        # Send Summary
        await self.agent.process({
            "sender": "test", "receiver": "doc-factory-agent", "correlation_id": "corr-3", "token": "t",
            "type": "output.doc_factory",
            "payload": {"correlation_id": "corr-3", "fragment_type": "Summary", "content": "Summary text"}
        })
        # Send Risks
        await self.agent.process({
            "sender": "test", "receiver": "doc-factory-agent", "correlation_id": "corr-3", "token": "t",
            "type": "output.doc_factory",
            "payload": {"correlation_id": "corr-3", "fragment_type": "Risks", "content": "Risks text"}
        })
        # Send References & Finalize
        msg = {
            "sender": "test",
            "receiver": "doc-factory-agent",
            "correlation_id": "corr-3",
            "token": "t",
            "type": "output.doc_factory",
            "payload": {
                "correlation_id": "corr-3",
                "fragment_type": "References",
                "content": "References text",
                "finalize": True
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "success")
        draft_path = Path(res["payload"]["draft_path"])
        self.assertTrue(draft_path.exists())
        self.created_files.append(draft_path)

        content = draft_path.read_text(encoding="utf-8")
        self.assertIn("Summary text", content)
        self.assertIn("Risks text", content)
        self.assertIn("References text", content)

    async def test_html_stripping(self):
        msg = {
            "sender": "test",
            "receiver": "doc-factory-agent",
            "correlation_id": "corr-html",
            "token": "t",
            "type": "output.doc_factory",
            "payload": {
                "correlation_id": "corr-html",
                "fragment_type": "Summary",
                "content": "<div>Some <b>HTML</b> tags.</div>"
            }
        }
        await self.agent.process(msg)
        fragment = self.agent.drafts["corr-html"]["fragments"][0]
        self.assertEqual(fragment, "Some HTML tags.")

    async def test_url_redaction(self):
        msg = {
            "sender": "test",
            "receiver": "doc-factory-agent",
            "correlation_id": "corr-urls",
            "token": "t",
            "type": "output.doc_factory",
            "payload": {
                "correlation_id": "corr-urls",
                "fragment_type": "Summary",
                "content": "Links: https://google.com and file:///etc/passwd and javascript:alert(1) and http://aero.vyu"
            }
        }
        await self.agent.process(msg)
        fragment = self.agent.drafts["corr-urls"]["fragments"][0]
        self.assertIn("https://google.com", fragment)
        self.assertIn("http://aero.vyu", fragment)
        self.assertIn("[URL REDACTED]", fragment)
        self.assertNotIn("file://", fragment)
        self.assertNotIn("javascript:", fragment)

    async def test_formula_escaping(self):
        msg = {
            "sender": "test",
            "receiver": "doc-factory-agent",
            "correlation_id": "corr-formula",
            "token": "t",
            "type": "output.doc_factory",
            "payload": {
                "correlation_id": "corr-formula",
                "fragment_type": "Summary",
                "content": "=SUM(A1:A5)"
            }
        }
        await self.agent.process(msg)
        fragment = self.agent.drafts["corr-formula"]["fragments"][0]
        self.assertEqual(fragment, "'=SUM(A1:A5)")

    async def test_provenance_preservation(self):
        provenance = {
            "provenance_id": "prov-test-99",
            "sources": ["scraped_web", "pdf_docs"],
            "risk_flags": ["has_sensitive"]
        }
        msg = {
            "sender": "test",
            "receiver": "doc-factory-agent",
            "correlation_id": "corr-prov",
            "token": "t",
            "type": "output.doc_factory",
            "payload": {
                "correlation_id": "corr-prov",
                "fragment_type": "Summary",
                "content": "Actual Content.",
                "provenance": provenance
            }
        }
        await self.agent.process(msg)
        fragment = self.agent.drafts["corr-prov"]["fragments"][0]
        self.assertIn("[PROV_BEGIN] provenance_id:prov-test-99", fragment)
        self.assertIn('sources:["scraped_web", "pdf_docs"]', fragment)
        self.assertIn('risk_flags:["has_sensitive"]', fragment)
        self.assertIn("[PROV_END]", fragment)
        self.assertIn("Actual Content.", fragment)

    async def test_assembly_lock_contention(self):
        # Pre-seed sections so finalize is possible
        await self.agent.process({
            "sender": "test", "receiver": "doc-factory-agent", "correlation_id": "corr-lock", "token": "t",
            "type": "output.doc_factory",
            "payload": {"correlation_id": "corr-lock", "fragment_type": "Summary", "content": "Summary text"}
        })
        await self.agent.process({
            "sender": "test", "receiver": "doc-factory-agent", "correlation_id": "corr-lock", "token": "t",
            "type": "output.doc_factory",
            "payload": {"correlation_id": "corr-lock", "fragment_type": "Risks", "content": "Risks text"}
        })
        
        async def mock_acquire_lock(path):
            return False
            
        with patch("aerovyu.core.file_lock.acquire_lock", mock_acquire_lock):
            msg = {
                "sender": "test",
                "receiver": "doc-factory-agent",
                "correlation_id": "corr-lock",
                "token": "t",
                "type": "output.doc_factory",
                "payload": {
                    "correlation_id": "corr-lock",
                    "fragment_type": "References",
                    "content": "References text",
                    "finalize": True
                }
            }
            fut = asyncio.get_running_loop().create_future()
            async def mock_send_message(receiver, response):
                if receiver == "test":
                    fut.set_result(response)
            self.bus.send_message = mock_send_message
            
            await self.agent.process(msg)
            res = await asyncio.wait_for(fut, 6.0)
            self.assertEqual(res["payload"]["status"], "error")
            self.assertIn("locked by another process", res["payload"]["error"])


class TestMultiFormatExporter(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.agent = MultiFormatExporterAgent("exporter-agent", self.bus, self.ta)
        await self.bus.register("exporter-agent", ["output.exporter"])
        await self.bus.register("test", ["output.exporter"])
        
        # Create a mock draft markdown file
        self.draft_path = self.path / "draft_test_doc.md"
        self.draft_path.write_text(
            "# Title Heading\n\n"
            "## Summary\n"
            "This is the summary of draft.\n\n"
            "## Risks\n"
            "Some high risks outlined here.\n\n"
            "## References\n"
            "Standard paper reference.\n\n"
            "[PROV_BEGIN] provenance_id:prov-ex sources:[\"src\"] risk_flags:[] [PROV_END]\n",
            encoding="utf-8"
        )
        self.created_files = [self.draft_path]

    async def asyncTearDown(self):
        self.temp_dir.cleanup()
        for f in self.created_files:
            try:
                p = Path(f)
                if p.exists():
                    p.unlink()
            except Exception:
                pass
        if Path("output").exists():
            for f in Path("output").glob("*"):
                if f.is_file() and ("draft_test_doc" in f.name or "test" in f.name):
                    try:
                        f.unlink()
                    except Exception:
                        pass

    async def test_json_export_whitelist(self):
        msg = {
            "sender": "test",
            "receiver": "exporter-agent",
            "correlation_id": "corr-json",
            "token": "t",
            "type": "output.exporter",
            "payload": {
                "draft_path": str(self.draft_path),
                "target_format": "json"
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "success")
        
        export_path = Path(res["payload"]["export_path"])
        self.assertTrue(export_path.exists())
        self.created_files.append(export_path)

        data = json.loads(export_path.read_text(encoding="utf-8"))
        self.assertEqual(data["correlation_id"], "draft_test_doc")
        self.assertIn("Summary", data["sections"])
        self.assertIn("content", data)
        self.assertIn("provenance", data)
        self.assertEqual(data["provenance"][0]["provenance_id"], "prov-ex")
        self.assertNotIn("agent_id", data)

    async def test_json_scrub_internal_metadata(self):
        leak_draft = self.path / "draft_leak.md"
        leak_draft.write_text(
            "# Summary\n"
            "This is summary content with leaked agent_id here.\n"
            "# Risks\n"
            "# References\n",
            encoding="utf-8"
        )
        self.created_files.append(leak_draft)

        msg = {
            "sender": "test",
            "receiver": "exporter-agent",
            "correlation_id": "corr-leak",
            "token": "t",
            "type": "output.exporter",
            "payload": {
                "draft_path": str(leak_draft),
                "target_format": "json"
            }
        }

        with self.assertRaises(ExportSanitisationError):
            await self.agent.process(msg)

    async def test_excel_formula_escaping(self):
        formula_draft = self.path / "draft_formula.md"
        formula_draft.write_text(
            "# =SUM(B1:B10)\n"
            "=A1+A2\n"
            "# Summary\n"
            "# Risks\n"
            "# References\n",
            encoding="utf-8"
        )
        self.created_files.append(formula_draft)

        msg = {
            "sender": "test",
            "receiver": "exporter-agent",
            "correlation_id": "corr-form",
            "token": "t",
            "type": "output.exporter",
            "payload": {
                "draft_path": str(formula_draft),
                "target_format": "csv"
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "success")

        csv_path = Path(res["payload"]["export_path"])
        self.assertTrue(csv_path.exists())
        self.created_files.append(csv_path)

        csv_content = csv_path.read_text(encoding="utf-8")
        self.assertIn("'=SUM(B1:B10)", csv_content)
        self.assertIn("'=A1+A2", csv_content)

    async def test_risk_flag_block(self):
        msg = {
            "sender": "test",
            "receiver": "exporter-agent",
            "correlation_id": "corr-block",
            "token": "t",
            "type": "output.exporter",
            "payload": {
                "draft_path": str(self.draft_path),
                "target_format": "json",
                "risk_flags": ["paywalled_source"],
                "user_acknowledged": False
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "blocked")
        self.assertTrue(res["payload"]["requires_acknowledgment"])

    async def test_risk_flag_acknowledged_bypass(self):
        msg = {
            "sender": "test",
            "receiver": "exporter-agent",
            "correlation_id": "corr-bypass",
            "token": "t",
            "type": "output.exporter",
            "payload": {
                "draft_path": str(self.draft_path),
                "target_format": "json",
                "risk_flags": ["paywalled_source"],
                "user_acknowledged": True
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "success")

        json_path = Path(res["payload"]["export_path"])
        self.assertTrue(json_path.exists())
        self.created_files.append(json_path)

        data = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertIn("WARNING: This document contains content from paywalled sources.", data["content"])

    async def test_pdf_generation_basic(self):
        msg = {
            "sender": "test",
            "receiver": "exporter-agent",
            "correlation_id": "corr-pdf",
            "token": "t",
            "type": "output.exporter",
            "payload": {
                "draft_path": str(self.draft_path),
                "target_format": "pdf"
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "success")

        pdf_path = Path(res["payload"]["export_path"])
        self.assertTrue(pdf_path.exists())
        self.created_files.append(pdf_path)

        pdf_data = pdf_path.read_bytes()
        self.assertTrue(pdf_data.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf_data.strip().endswith(b"%%EOF"))

    async def test_xmp_sidecar_created(self):
        msg = {
            "sender": "test",
            "receiver": "exporter-agent",
            "correlation_id": "corr-xmp",
            "token": "t",
            "type": "output.exporter",
            "payload": {
                "draft_path": str(self.draft_path),
                "target_format": "pdf",
                "risk_flags": ["paywalled_source"],
                "user_acknowledged": True
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "success")

        xmp_path = Path(res["payload"]["xmp_sidecar"])
        self.assertTrue(xmp_path.exists())
        self.created_files.append(xmp_path)

        xmp_content = xmp_path.read_text(encoding="utf-8")
        self.assertIn("draft_test_doc", xmp_content)
        self.assertIn("contentHash", xmp_content)
        self.assertIn("paywalled_source", xmp_content)

    async def test_pdf_font_reference(self):
        msg = {
            "sender": "test",
            "receiver": "exporter-agent",
            "correlation_id": "corr-pdf-font",
            "token": "t",
            "type": "output.exporter",
            "payload": {
                "draft_path": str(self.draft_path),
                "target_format": "pdf"
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "success")

        pdf_path = Path(res["payload"]["export_path"])
        self.assertTrue(pdf_path.exists())
        self.created_files.append(pdf_path)

        pdf_data = pdf_path.read_bytes()
        self.assertIn(b"/F1", pdf_data)
        self.assertIn(b"/Courier", pdf_data)

    async def test_csv_comma_escaping(self):
        comma_draft = self.path / "draft_comma.md"
        comma_draft.write_text(
            "# Hello, world\n"
            "Some content.\n"
            "# Summary\n"
            "# Risks\n"
            "# References\n",
            encoding="utf-8"
        )
        self.created_files.append(comma_draft)

        msg = {
            "sender": "test",
            "receiver": "exporter-agent",
            "correlation_id": "corr-comma",
            "token": "t",
            "type": "output.exporter",
            "payload": {
                "draft_path": str(comma_draft),
                "target_format": "csv"
            }
        }
        fut = asyncio.get_running_loop().create_future()
        async def mock_send_message(receiver, response):
            if receiver == "test":
                fut.set_result(response)
        self.bus.send_message = mock_send_message

        await self.agent.process(msg)
        res = await asyncio.wait_for(fut, 5.0)
        self.assertEqual(res["payload"]["status"], "success")

        csv_path = Path(res["payload"]["export_path"])
        self.assertTrue(csv_path.exists())
        self.created_files.append(csv_path)

        csv_content = csv_path.read_text(encoding="utf-8")
        self.assertIn('"Hello, world"', csv_content)

    async def test_xmp_sidecar_validation(self):
        with self.assertRaises(ExportSanitisationError):
            self.agent._validate_xmp("nonexistent.xmp")

    async def test_scrubber_passes_clean_document(self):
        clean_bytes = b"This is a safe and clean public domain document."
        self.agent._scan_for_leaks(clean_bytes)
