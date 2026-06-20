"""tests/test_phase14.py – Core unit tests for AeroVyu Phase 14 features and hardening.

Covers:
1. HealthBotAgent registration and capabilities
2. HealthBotAgent responding to ping action
3. HealthBotAgent rejecting invalid action
4. System state healthy/degraded transitions
5. TeluguPhraseEngine directional detection
6. TeluguPhraseEngine Telugu to English phrase lookup
7. TeluguPhraseEngine English to Telugu intent mapping
8. TeluguPhraseEngine Pronoun+Verb conjugation
9. TeluguPhraseEngine phonetic transliteration fallback
10. TeluguPhraseEngine hybrid translation (preserving unknown words)
11. DiagramUtility generate_flow_line output structure
12. DiagramUtility generate_animated_svg document elements
13. OCRAgent handwriting config setup
14. TelegramAgent concurrency Semaphore limits
15. SkillsAgent feedback storage and biasing selection
16. MultiFormatExporter export_legal_pdf outputs & metadata certs
"""

import asyncio
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, AsyncMock, patch

from aerovyu.agents.orchestration.health_bot import HealthBotAgent
from aerovyu.core.system_state import mark_healthy, mark_degraded, is_healthy
from aerovyu.agents.data_intake.telugu_phrase_engine import TeluguPhraseEngine
from aerovyu.agents.orchestration.skills_agent import SkillsAgent
from aerovyu.agents.telegram.telegram_agent import TelegramAgent
from aerovyu.agents.data_intake.ocr_agent import OCRAgent
from aerovyu.core.diagram_utility import DiagramUtility
from aerovyu.agents.output_docs.doc_factory import DocFactoryAgent
from aerovyu.agents.output_docs.multi_format_exporter import MultiFormatExporterAgent
from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core.schema import Message


class TestPhase14Unit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.priv_path = Path(self.tmp) / "private_key.pem"
        self.pub_path = Path(self.tmp) / "public_key.pem"
        self.ta = TokenAuthority(self.priv_path, self.pub_path)
        self.bus = MessageBus()

    def tearDown(self):
        try:
            shutil.rmtree(self.tmp)
        except Exception:
            pass

    # 1. HealthBotAgent Registration
    def test_health_bot_registration(self):
        async def run_test():
            agent = HealthBotAgent("health-agent", self.bus, self.ta)
            self.assertEqual(agent.agent_id, "health-agent")
            self.assertIn("orchestrator.health", agent.capabilities)
        asyncio.run(run_test())

    # 2. HealthBotAgent responds to ping
    def test_health_bot_ping(self):
        async def run_test():
            agent = HealthBotAgent("health-agent", self.bus, self.ta)
            msg = Message(
                sender="test-caller",
                receiver="health-agent",
                correlation_id="corr-1",
                token="dummy",
                type="health.query",
                payload={"action": "ping"}
            )
            
            # Mock send_response
            agent.send_response = AsyncMock()
            await agent.process(msg)
            
            agent.send_response.assert_called_once()
            called_args = agent.send_response.call_args[0]
            self.assertEqual(called_args[1].get("status"), "ok")
            self.assertEqual(called_args[1].get("agent_id"), "health-agent")

        asyncio.run(run_test())

    # 3. HealthBotAgent rejects invalid action
    def test_health_bot_invalid_action(self):
        async def run_test():
            agent = HealthBotAgent("health-agent", self.bus, self.ta)
            msg = Message(
                sender="test-caller",
                receiver="health-agent",
                correlation_id="corr-2",
                token="dummy",
                type="health.query",
                payload={"action": "invalid"}
            )
            agent.send_response = AsyncMock()
            await agent.process(msg)
            
            agent.send_response.assert_called_once()
            resp = agent.send_response.call_args[0][1]
            self.assertEqual(resp.get("status"), "error")
            self.assertIn("Unknown action", resp.get("error"))

        asyncio.run(run_test())

    # 4. System state transitions
    def test_system_state_transitions(self):
        mark_healthy()
        self.assertTrue(is_healthy())
        
        mark_degraded()
        self.assertFalse(is_healthy())
        
        mark_healthy()
        self.assertTrue(is_healthy())

    # 5. TeluguPhraseEngine direction detection
    def test_telugu_phrase_engine_detect_direction(self):
        self.assertEqual(TeluguPhraseEngine._detect_direction("నమస్కారం"), "te_to_en")
        self.assertEqual(TeluguPhraseEngine._detect_direction("Hello there"), "en_to_te")

    # 6. TeluguPhraseEngine te -> en translation
    def test_telugu_phrase_engine_translate_te_to_en(self):
        res1 = TeluguPhraseEngine.translate("నమస్కారం")
        self.assertEqual(res1.lower(), "hello")
        
        res2 = TeluguPhraseEngine.translate("శుభోదయం అమ్మ")
        self.assertIn("good morning", res2.lower())
        self.assertIn("mother", res2.lower())

    # 7. TeluguPhraseEngine en -> te translation
    def test_telugu_phrase_engine_translate_en_to_te(self):
        res1 = TeluguPhraseEngine.translate("get news")
        self.assertEqual(res1, "వార్తలు కావాలి")
        
        res2 = TeluguPhraseEngine.translate("help me")
        self.assertEqual(res2, "సహాయం చేయండి")

    # 8. TeluguPhraseEngine pronoun + verb synthesis
    def test_telugu_phrase_engine_pronoun_verb(self):
        res1 = TeluguPhraseEngine.translate("I eat")
        self.assertEqual(res1, "నేను తింటాను")
        
        res2 = TeluguPhraseEngine.translate("They run")
        self.assertEqual(res2, "వారు పరుగెత్తుతారు")

    # 9. TeluguPhraseEngine phonetic transliteration
    def test_telugu_phrase_engine_transliteration(self):
        # "bad" isn't matched by dictionary or rules, fall back to character map
        res = TeluguPhraseEngine.translate("xyz")
        # should map x -> కస, y -> య, z -> జ
        self.assertEqual(res, "కసయజ")

    # 10. TeluguPhraseEngine hybrid translation (unknown word preservation)
    def test_telugu_phrase_engine_hybrid(self):
        res = TeluguPhraseEngine.translate("అమ్మ went to shop")
        self.assertIn("mother", res.lower())
        self.assertIn("went", res)

    # 11. DiagramUtility flow line generation
    def test_diagram_utility_flow_line(self):
        line = DiagramUtility.generate_flow_line((0, 0), (100, 100), "gradient")
        self.assertIn("<path", line)
        self.assertIn("class=\"flow-line gradient-line\"", line)

    # 12. DiagramUtility animated SVG structure
    def test_diagram_utility_animated_svg(self):
        svg = DiagramUtility.generate_animated_svg()
        self.assertIn("<svg", svg)
        self.assertIn("</svg>", svg)
        self.assertIn("<linearGradient id=\"nodeGrad\"", svg)
        self.assertIn(".pulse-glow", svg)
        self.assertIn("AeroVyu Architecture Flow", svg)

    # 13. OCRAgent handwriting config setup
    def test_ocr_handwriting_config(self):
        async def run_test():
            agent = OCRAgent("ocr-agent", self.bus, self.ta, ollama_worker=None)
            
            # Staging folder and dummy image file
            os.makedirs("staging", exist_ok=True)
            dummy_img = "staging/test_handwriting.png"
            with open(dummy_img, "w") as f:
                f.write("mock png data")
                
            msg = Message(
                sender="test-caller",
                receiver="ocr-agent",
                correlation_id="corr-ocr",
                token="dummy",
                type="data.ocr",
                payload={"image_path": dummy_img, "mode": "handwriting"}
            )
            
            import sys
            mock_pytess = MagicMock()
            mock_pil = MagicMock()
            with patch.dict("sys.modules", {"pytesseract": mock_pytess, "PIL": mock_pil}):
                mock_pytess.image_to_string.return_value = "Extracted Handwriting Text"
                
                agent.send_response = AsyncMock()
                await agent.process(msg)
                
                mock_pytess.image_to_string.assert_called_once()
                self.assertEqual(mock_pytess.image_to_string.call_args[1].get("config"), "--psm 6")
                
            try:
                os.remove(dummy_img)
            except Exception:
                pass

        asyncio.run(run_test())

    # 14. TelegramAgent concurrency Semaphore limits
    def test_telegram_concurrency_limit(self):
        async def run_test():
            # Setup environment variables for boots
            os.environ["AEROVYU_TELEGRAM_TOKEN"] = "mock_token"
            os.environ["AEROVYU_TELEGRAM_WHITELIST"] = "12345"
            
            agent = TelegramAgent("telegram-agent", self.bus, self.ta, data_vault=MagicMock())
            agent._send_message = AsyncMock()
            
            # Setup active requests count to 2 (reaches capacity limit of 2 requests)
            agent._active_requests = 2
            
            update = {
                "update_id": 999,
                "message": {
                    "chat": {"id": 12345},
                    "from": {"id": 12345},
                    "text": "Hello bot"
                }
            }
            
            await agent._handle_update(update)
            
            # Verify it sends "One moment" rejection message immediately
            agent._send_message.assert_called_once()
            self.assertEqual(agent._send_message.call_args[0][1], "One moment — finishing another request first.")

        asyncio.run(run_test())

    # 15. SkillsAgent feedback storage and biasing selection
    def test_skills_agent_feedback_loop(self):
        async def run_test():
            db_path = Path(self.tmp) / "skills_feedback.db"
            agent = SkillsAgent(
                agent_id="skills-agent",
                bus=self.bus,
                token_authority=self.ta,
                ollama_worker=MagicMock(),
                feedback_db_path=str(db_path)
            )
            
            # Register mock skill to classifications
            agent.skill_registry = {
                "web_scraper": {
                    "category": "utility",
                    "preferred_model": "phi3:mini",
                    "system_prompt_addition": "Scrape web helper"
                }
            }
            
            # 1. Dispatch a feedback message
            feedback_msg = {
                "action": "feedback",
                "task_id": "task-test",
                "skills_used": ["web_scraper"],
                "confidence_score": 0.95,
                "discrepancy": False,
                "intent_hash": "c001beef",
                "score": 0.95
            }
            
            await agent._handle_feedback(feedback_msg)
            
            # 2. Check if database holds the entry
            import sqlite3
            conn = sqlite3.connect(str(db_path))
            cursor = conn.execute("SELECT intent_hash, skill_set, score FROM skill_feedback")
            row = cursor.fetchone()
            conn.close()
            
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "c001beef")
            self.assertEqual(row[1], "web_scraper")
            self.assertEqual(row[2], 0.95)

        asyncio.run(run_test())

    # 16. MultiFormatExporter export_legal_pdf outputs & metadata certs
    def test_legal_pdf_metadata(self):
        async def run_test():
            exporter = MultiFormatExporterAgent("exporter-agent", self.bus, self.ta)
            
            audit_row = {
                "log_id": "log-abc-123",
                "source": "public_web",
                "query": "Is clean drinking water a legal right in India?",
                "correlation_id": "test-legal-correlation"
            }
            
            markdown_text = (
                "# Supreme Court of India Decisions\n"
                "Clean drinking water is recognized under Article 21 of the Indian Constitution as a fundamental right.\n"
            )
            
            pdf_path_str = exporter.export_legal_pdf(markdown_text, audit_row)
            
            pdf_path = Path(pdf_path_str)
            self.assertTrue(pdf_path.exists())
            
            # Verify companion Section 65B certificate file exists
            cert_path = Path(pdf_path_str.replace(".pdf", ".cert.json"))
            self.assertTrue(cert_path.exists())
            
            # Verify cert contents
            with open(cert_path, "r", encoding="utf-8") as f:
                cert = json.load(f)
            self.assertEqual(cert.get("section_65b_compliance"), True)
            self.assertEqual(cert.get("certified_by"), "AeroVyu TokenAuthority")
            self.assertIsNotNone(cert.get("signature_hex"))
            
            # Clean up
            try:
                pdf_path.unlink()
                cert_path.unlink()
            except Exception:
                pass
        asyncio.run(run_test())


if __name__ == "__main__":
    unittest.main()
