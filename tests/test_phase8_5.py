import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, AsyncMock

class MockBus:
    def __init__(self):
        self.sent = []

    async def send_message(self, target, message):
        self.sent.append((target, message))

    async def register(self, agent_id, capabilities):
        pass

    async def discover(self, capability):
        return []

class MockTokenAuthority:
    def create_token(self, session_id, capabilities, lifespan=3600):
        return "mock-jwt"

    def verify_token(self, token, required_capability):
        return {"sub": "test", "capabilities": [required_capability]}

class MockOllamaWorker:
    def __init__(self, response="[]"):
        self.response = response
        self.calls = []

    async def enqueue(self, system_prompt, user_prompt, timeout=30.0, model_override=None):
        self.calls.append({"system_prompt": system_prompt, "user_prompt": user_prompt, "model_override": model_override})
        return {"content": self.response}

class TestSkillsAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bus = MockBus()
        self.token_authority = MockTokenAuthority()
        self.ollama_worker = MockOllamaWorker()
        self.wiki_index = {}

        self.skills_dir = tempfile.mkdtemp(prefix="aerovyu_skills_")
        subdirs = ["core", "domain", "restricted", "meta"]
        for sub in subdirs:
            os.makedirs(os.path.join(self.skills_dir, sub), exist_ok=True)

        # Write all 25 valid skills
        skills_data = {
            "core/rate_limiter.md": ("Rate Limiter", "core", "default", "Rate limit desc", "Limit requests.", "none", "any"),
            "core/session_rotation.md": ("Session Rotation", "core", "default", "Rotate sessions.", "Rotate context.", "none", "any"),
            "core/skill_auto_selector.md": ("Skill Auto Selector", "core", "phi3:mini", "Auto select.", "Select skills.", "none", "orchestrator.skills"),
            "core/key_rotation_scheduler.md": ("Key Rotation Scheduler", "core", "default", "Rotate keys.", "Rotate AES keys.", "none", "crypto.audit"),
            "core/storage_janitor.md": ("Storage Janitor", "core", "default", "Clean storage.", "Clean old files.", "none", "any"),
            "core/local_backup_recovery.md": ("Local Backup & Recovery", "core", "default", "Backup data.", "Backup vault.", "none", "any"),
            "core/wiki_garbage_collector.md": ("Wiki Garbage Collector", "core", "default", "GC wikis.", "Archive old wikis.", "none", "any"),
            "domain/web_scraper.md": ("Web Scraper", "domain", "default", "Scrape web.", "Scrape safely.", "none", "data.scrape"),
            "domain/translator.md": ("Translator", "domain", "translategemma:4b", "Translate text.", "Translate languages.", "telugu_script_corrector", "data.translate"),
            "domain/stock_analyst.md": ("Stock Analyst", "domain", "phi3:mini", "Analyze stocks.", "Stock trends.", "none", "finance.analyze"),
            "domain/document_factory.md": ("Document Factory", "domain", "phi4-mini:latest", "Assemble docs.", "Build reports.", "none", "output.document"),
            "domain/tax_calculator.md": ("Tax Calculator", "domain", "phi3:mini", "Compute tax.", "Tax math.", "none", "finance.calculate"),
            "domain/loan_amortization.md": ("Loan Amortization", "domain", "default", "Loan math.", "EMI tables.", "none", "finance.calculate"),
            "domain/prescription_ocr_reminder.md": ("Prescription OCR & Reminder", "domain", "granite3.2-vision:2b", "OCR pills.", "Read prescriptions.", "none", "data.ocr"),
            "domain/telugu_script_corrector.md": ("Telugu Script Corrector", "domain", "default", "Fix Telugu.", "OCR correction.", "translator", "data.ocr"),
            "domain/contract_clause_risk_scorer.md": ("Contract Clause Risk Scorer", "domain", "deepseek-r1:1.5b", "Score clauses.", "Legal risk.", "none", "compliance.audit"),
            "domain/multi_user_preference_resolver.md": ("Multi-User Preference Resolver", "domain", "default", "Resolve prefs.", "Family prefs.", "none", "telegram.manage"),
            "restricted/git_workflow.md": ("Git Workflow", "restricted", "qwen2.5-coder:3b", "Git ops.", "Git safely.", "file_encryptor", "code.git"),
            "restricted/file_encryptor.md": ("File Encryptor", "restricted", "default", "Encrypt files.", "AES encrypt.", "git_workflow", "crypto.encrypt"),
            "meta/pre_mortem.md": ("Pre-Mortem Analysis", "meta", "phi3:mini", "Pre mortem.", "Assume failure.", "none", "any"),
            "meta/adversarial_analysis.md": ("Adversarial Analysis", "meta", "deepseek-r1:1.5b", "Red team.", "Attack plan.", "none", "any"),
            "meta/confidence_calibration.md": ("Confidence Calibration", "meta", "phi3:mini", "Calibrate.", "Score confidence.", "none", "any"),
            "meta/constitutional_guardrail.md": ("Constitutional Guardrail", "meta", "default", "Hard rules.", "Safety rules.", "none", "any"),
            "meta/hitl_gate.md": ("HITL Gate", "meta", "phi4-mini:latest", "Human gate.", "Escalate human.", "none", "any"),
            "meta/prompt_template_hardening.md": ("Prompt Template Hardening", "meta", "phi3:mini", "Harden prompts.", "Fix injection.", "none", "security.audit"),
        }
        for rel, (name, cat, model, desc, prompt, conflicts, cap) in skills_data.items():
            path = os.path.join(self.skills_dir, rel)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"# {name}\n## Category\n{cat}\n## Preferred Model\n{model}\n## Description\n{desc}\n## System Prompt Addition\n{prompt}\n## Conflicts With\n{conflicts}\n## Requires Capability\n{cap}\n")

        # Malformed skill
        broken_path = os.path.join(self.skills_dir, "core", "broken.md")
        with open(broken_path, "w", encoding="utf-8") as f:
            f.write("# Broken Skill\n## Category\ncore\n")

        from aerovyu.agents.orchestration.skills_agent import SkillsAgent
        self.agent = SkillsAgent("agent-skills", self.bus, self.token_authority, self.ollama_worker, self.wiki_index)
        self.agent._skills_dir = self.skills_dir
        self.agent._load_all_skills()

    async def test_load_all_skills(self):
        self.assertGreaterEqual(len(self.agent.skill_registry), 25)
        self.assertIn("rate_limiter", self.agent.skill_registry)

    async def test_detect_skills(self):
        self.ollama_worker.response = json.dumps(["web_scraper", "stock_analyst"])
        result = None
        async def capture():
            nonlocal result
            result = await asyncio.wait_for(self.agent._handle_detect({"user_message": "test"}), timeout=5.0)
        await capture()
        self.assertEqual(result["status"], "success")
        self.assertGreaterEqual(len(result["skills"]), 2)

    async def test_detect_skills_empty(self):
        self.ollama_worker.response = "[]"
        result = await asyncio.wait_for(self.agent._handle_detect({"user_message": "test"}), timeout=5.0)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["skills"], [])

    async def test_detect_skills_conflict_resolution(self):
        self.ollama_worker.response = json.dumps(["translator", "telugu_script_corrector"])
        result = await asyncio.wait_for(self.agent._handle_detect({"user_message": "test"}), timeout=5.0)
        self.assertEqual(result["status"], "success")
        names = [s["name"] for s in result["skills"]]
        self.assertIn("translator", names)
        self.assertNotIn("telugu_script_corrector", names)

    async def test_enrich_payload(self):
        result = await asyncio.wait_for(
            self.agent._handle_enrich({"task_payload": {}, "skill_names": ["rate_limiter"]}), timeout=5.0)
        self.assertIn("skills_context", result["enriched_payload"])
        skills_ctx = result["enriched_payload"]["skills_context"]
        self.assertGreater(len(skills_ctx), 0)
        self.assertEqual(skills_ctx[0]["preferred_model"], "default")

    async def test_enrich_payload_truncation(self):
        long_skill_path = os.path.join(self.skills_dir, "core", "long_skill.md")
        with open(long_skill_path, "w", encoding="utf-8") as f:
            f.write("# Long Skill\n## Category\ncore\n## Preferred Model\ndefault\n## Description\nLong.\n")
            f.write(f"## System Prompt Addition\n{'x' * 2500}\n")
            f.write("## Conflicts With\nnone\n## Requires Capability\nany\n")
        self.agent._load_all_skills()
        result = await asyncio.wait_for(
            self.agent._handle_enrich({"task_payload": {}, "skill_names": ["long_skill", "rate_limiter"]}), timeout=5.0)
        self.assertLessEqual(len(result["enriched_payload"]["skills_context"]), 1)

    async def test_conflict_resolution(self):
        result = await asyncio.wait_for(
            self.agent._handle_resolve_conflicts({"skill_names": ["git_workflow", "file_encryptor"]}), timeout=5.0)
        self.assertEqual(result["status"], "conflict")

    async def test_conflict_resolution_compatible(self):
        result = await asyncio.wait_for(
            self.agent._handle_resolve_conflicts({"skill_names": ["rate_limiter"]}), timeout=5.0)
        self.assertEqual(result["status"], "compatible")

    async def test_list_skills(self):
        result = await asyncio.wait_for(self.agent._handle_list(), timeout=5.0)
        self.assertGreaterEqual(len(result["skills"]), 25)

    async def test_malformed_skill_skip(self):
        self.assertNotIn("broken", self.agent.skill_registry)

    async def test_unknown_action(self):
        msg = {"payload": {"action": "fly_to_moon"}, "sender": "test", "correlation_id": "x"}
        self.agent.send_response = AsyncMock()
        await self.agent.process(msg)
        self.agent.send_response.assert_called_once()
        call_args = self.agent.send_response.call_args[0]
        self.assertEqual(call_args[1]["status"], "error")

    async def test_task_fragmenter_propagates_skills(self):
        from aerovyu.agents.orchestration.task_fragmenter import TaskFragmenterAgent
        
        class TaskFragmenterMockBus:
            def __init__(self):
                self.sent = []
                self.queues = {}

            async def register(self, agent_id, capabilities):
                self.queues[agent_id] = asyncio.Queue()

            async def unregister(self, agent_id):
                if agent_id in self.queues:
                    del self.queues[agent_id]

            async def get_queue(self, agent_id):
                if agent_id not in self.queues:
                    self.queues[agent_id] = asyncio.Queue()
                return self.queues[agent_id]

            async def send_message(self, target, message):
                self.sent.append((target, message))
                
                if target == "agent-skills":
                    payload = message.get("payload", {})
                    action = payload.get("action", "")
                    if action == "enrich":
                        enriched_payload = payload.get("task_payload", {}).copy()
                        enriched_payload["skills_context"] = [
                            {"name": s_name, "prompt_addition": "Added.", "preferred_model": "default"}
                            for s_name in payload.get("skill_names", [])
                        ]
                        
                        resp = {
                            "sender": "agent-skills",
                            "receiver": message["sender"],
                            "correlation_id": message["correlation_id"],
                            "token": "mock-token",
                            "type": "response",
                            "payload": {
                                "status": "success",
                                "enriched_payload": enriched_payload
                            }
                        }
                        
                        sender_id = message["sender"]
                        if sender_id in self.queues:
                            await self.queues[sender_id].put(resp)
                elif target in self.queues:
                    await self.queues[target].put(message)

        mock_bus = TaskFragmenterMockBus()
        fragmenter = TaskFragmenterAgent("agent-task-fragmenter", mock_bus, self.token_authority, self.wiki_index)
        
        await mock_bus.register("test-caller", [])
        
        msg = {
            "sender": "test-caller",
            "receiver": "agent-task-fragmenter",
            "correlation_id": "test-corr",
            "token": "mock-token",
            "type": "orchestrator.fragment",
            "payload": {
                "task": "Scrape some website",
                "skills_context": [{"name": "web_scraper"}]
            }
        }
        
        await fragmenter.process(msg)
        
        caller_queue = await mock_bus.get_queue("test-caller")
        response = await asyncio.wait_for(caller_queue.get(), timeout=5.0)
        
        self.assertEqual(response["payload"]["status"], "success")
        sub_tasks = response["payload"]["sub_tasks"]
        self.assertGreater(len(sub_tasks), 0)
        
        for st in sub_tasks:
            self.assertIn("skills_context", st["payload"])
            self.assertEqual(st["payload"]["skills_context"][0]["name"], "web_scraper")
            self.assertEqual(st["payload"]["skills_context"][0]["preferred_model"], "default")

        skills_sent = [m for target, m in mock_bus.sent if target == "agent-skills"]
        self.assertGreater(len(skills_sent), 0)
        self.assertEqual(skills_sent[0]["payload"]["action"], "enrich")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.skills_dir, ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
