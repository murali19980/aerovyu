"""
aerovyu/main.py – AeroVyu Production Launcher
==============================================
Starts all agents with staggered 0.2s delays, then blocks until Ctrl+C.
No demo sequences. No phase runs. Pure production boot.

Usage:
    python -m aerovyu.main
"""
import asyncio
import os
import sys
import time
import logging
from pathlib import Path
from typing import Optional

# ── Stdlib encoding fix ───────────────────────────────────────────────────────
try:
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    pass

# ── Core imports ──────────────────────────────────────────────────────────────
from aerovyu.core.config_loader import get_config, PROJECT_ROOT
from aerovyu.core.exceptions import AeroVyuError
from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core.encryption import DataVault
from aerovyu.core.ollama_worker import OllamaWorker
from aerovyu.core.ollama_proxy import OllamaProxy
from aerovyu.utils.logging import setup_logger
import aerovyu.core.system_state as SystemState

BANNER = r"""
=========================================================
      _                   _   _
     / \   ___ _ __ ___  \ \ / /   _ _   _
    / _ \ / _ \ '__/ _ \  \ V / | | | | | |
   / ___ \  __/ | | (_) |  | |  | |_| | |_| |
  /_/   \_\___|_|  \___/   |_|   \__,_|\__,_|
                 Production Kernel Online
=========================================================
"""


async def main() -> None:
    # ── Configuration & Logging ───────────────────────────────────────────────
    config = get_config()
    log_file = PROJECT_ROOT / "logs" / "kernel.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = setup_logger(
        name="aerovyu",
        log_level=config.get("log_level", "INFO"),
        log_file=str(log_file),
    )

    print(BANNER)
    logger.info("AeroVyu Production Kernel booting…", extra={"component": "main"})

    # ── Key paths ─────────────────────────────────────────────────────────────
    keys_dir          = Path(config["keys_dir_path"])
    private_key_path  = keys_dir / "private_key.pem"
    public_key_path   = keys_dir / "public_key.pem"
    vault_key_path    = keys_dir / "vault.key"

    # ── Core infrastructure ───────────────────────────────────────────────────
    logger.info("Initialising TokenAuthority…", extra={"component": "security"})
    token_authority = TokenAuthority(private_key_path, public_key_path)

    logger.info("Initialising DataVault…", extra={"component": "encryption"})
    data_vault = DataVault(vault_key_path)

    logger.info("Initialising MessageBus…", extra={"component": "bus"})
    bus = MessageBus(queue_size=config.get("bus_queue_size", 1000))

    logger.info("Initialising OllamaWorker + OllamaProxy…", extra={"component": "ollama"})
    Path("logs").mkdir(exist_ok=True)
    ollama_worker = OllamaWorker(model_name=config.get("ollama_model", "qwen2.5:7b"))
    ollama_proxy  = OllamaProxy(ollama_worker, audit_log_path="logs/ollama_audit.jsonl")
    logger.info("OllamaProxy audit log: logs/ollama_audit.jsonl", extra={"component": "ollama"})

    # ── Collect all asyncio tasks ─────────────────────────────────────────────
    tasks: list[asyncio.Task] = []
    db_agent = None       # kept separate for graceful shutdown

    def launch(coro, name: str) -> asyncio.Task:
        t = asyncio.create_task(coro, name=name)
        tasks.append(t)
        return t

    async def stagger() -> None:
        await asyncio.sleep(0.2)

    # ── OllamaWorker ──────────────────────────────────────────────────────────
    launch(ollama_worker.run(), "ollama-worker")
    await stagger()

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 1 – Orchestration
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Orchestration Guild…", extra={"component": "main"})

    from aerovyu.agents.orchestration.supervisor import SupervisorAgent
    from aerovyu.agents.orchestration.task_fragmenter import TaskFragmenterAgent
    from aerovyu.agents.orchestration.context_aggregator import ContextAggregatorAgent
    from aerovyu.agents.orchestration.confidence_agent import ConfidenceAgent
    from aerovyu.agents.orchestration.skills_agent import SkillsAgent
    from aerovyu.agents.orchestration.kernel_auditor import KernelAuditorAgent
    from aerovyu.agents.orchestration.scheduler import SchedulerAgent
    from aerovyu.agents.orchestration.benchmark_agent import BenchmarkAgent
    from aerovyu.agents.orchestration.working_memory_agent import WorkingMemoryAgent
    from aerovyu.agents.orchestration.wiki_sync_agent import WikiSyncAgent
    from aerovyu.agents.orchestration.agent_spawner import AgentSpawner
    from aerovyu.agents.orchestration.error_catcher import ErrorCatcherAgent

    supervisor_agent = SupervisorAgent("agent-supervisor", bus, token_authority, data_vault)
    launch(supervisor_agent.run(), "agent-supervisor")
    await stagger()

    task_fragmenter = TaskFragmenterAgent("agent-task-fragmenter", bus, token_authority)
    launch(task_fragmenter.run(), "agent-task-fragmenter")
    await stagger()

    context_aggregator = ContextAggregatorAgent("agent-aggregator", bus, token_authority)
    launch(context_aggregator.run(), "agent-aggregator")
    await stagger()

    confidence_agent = ConfidenceAgent("agent-confidence", bus, token_authority)
    launch(confidence_agent.run(), "agent-confidence")
    await stagger()

    skills_agent = SkillsAgent("agent-skills", bus, token_authority, ollama_worker)
    launch(skills_agent.run(), "agent-skills")
    await stagger()

    kernel_auditor = KernelAuditorAgent("agent-auditor", bus, token_authority)
    launch(kernel_auditor.run(), "agent-auditor")
    await stagger()

    scheduler_agent = SchedulerAgent("agent-scheduler", bus, token_authority)
    launch(scheduler_agent.run(), "agent-scheduler")
    await stagger()

    benchmark_agent = BenchmarkAgent("agent-benchmark", bus, token_authority)
    launch(benchmark_agent.run(), "agent-benchmark")
    await stagger()

    working_memory = WorkingMemoryAgent("agent-memory", bus, token_authority, data_vault)
    launch(working_memory.run(), "agent-memory")
    await stagger()

    wiki_sync = WikiSyncAgent("agent-wiki-sync", bus, token_authority)
    launch(wiki_sync.run(), "agent-wiki-sync")
    await stagger()

    agent_spawner = AgentSpawner("agent-spawner", bus, token_authority)
    launch(agent_spawner.run(), "agent-spawner")
    await stagger()

    error_catcher = ErrorCatcherAgent("agent-error-catcher", bus, token_authority)
    launch(error_catcher.run(), "agent-error-catcher")
    await stagger()

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 2 – Data Intake
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Data Intake Guild…", extra={"component": "main"})

    from aerovyu.agents.data_intake.proxy_agent import ProxyAgent
    from aerovyu.agents.data_intake.web_scraper import WebScraperAgent
    from aerovyu.agents.data_intake.context_cleanser import ContextCleanserAgent
    from aerovyu.agents.data_intake.translator import TranslatorAgent
    from aerovyu.agents.data_intake.ocr_agent import OCRAgent
    from aerovyu.agents.data_intake.voice_agent import VoiceAgent
    from aerovyu.agents.data_intake.newsletter_agent import NewsletterAgent

    proxy_agent = ProxyAgent("agent-proxy", bus, token_authority)
    launch(proxy_agent.run(), "agent-proxy")
    await stagger()

    scraper_agent = WebScraperAgent("agent-scraper", bus, token_authority, proxy_agent="agent-proxy")
    launch(scraper_agent.run(), "agent-scraper")
    await stagger()

    cleanser_agent = ContextCleanserAgent("agent-cleanser", bus, token_authority)
    launch(cleanser_agent.run(), "agent-cleanser")
    await stagger()

    translator_agent = TranslatorAgent("agent-translator", bus, token_authority, ollama_worker=ollama_worker)
    launch(translator_agent.run(), "agent-translator")
    await stagger()

    ocr_agent = OCRAgent("agent-ocr", bus, token_authority, ollama_worker=ollama_worker)
    launch(ocr_agent.run(), "agent-ocr")
    await stagger()

    voice_agent = VoiceAgent("agent-voice", bus, token_authority, ollama_worker=ollama_worker)
    launch(voice_agent.run(), "agent-voice")
    await stagger()

    newsletter_agent = NewsletterAgent(
        "agent-newsletter", bus, token_authority,
        data_vault=data_vault, ollama_worker=ollama_worker
    )
    launch(newsletter_agent.run(), "agent-newsletter")
    await stagger()

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 3 – Telegram Interface (only if token is configured)
    # ═══════════════════════════════════════════════════════════════════════════
    tg_token = os.environ.get("AEROVYU_TELEGRAM_TOKEN") or os.environ.get("AEROVYU_TELEGRAM_TOKEN_ENC")
    if tg_token:
        logger.info("Booting TelegramAgent…", extra={"component": "main"})
        from aerovyu.agents.telegram.telegram_agent import TelegramAgent
        telegram_agent = TelegramAgent("agent-telegram", bus, token_authority, data_vault)
        launch(telegram_agent.run(), "agent-telegram")
        SystemState.telegram_agent = telegram_agent
        await stagger()
    else:
        logger.warning(
            "AEROVYU_TELEGRAM_TOKEN not set – TelegramAgent will not start.",
            extra={"component": "main"},
        )

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 4 – Security & Compliance
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Security & Compliance Guild…", extra={"component": "main"})

    from aerovyu.agents.security_compliance.ip_auditor import IPAuditorAgent
    from aerovyu.agents.security_compliance.clean_room_extractor import CleanRoomExtractorAgent
    from aerovyu.agents.security_compliance.clean_room_synthesizer import CleanRoomSynthesizerAgent
    from aerovyu.agents.security_compliance.vuln_patcher import VulnPatcherAgent
    from aerovyu.agents.security_compliance.crypto_auditor import CryptoAuditorAgent
    from aerovyu.agents.security_compliance.injection_guard import InjectionGuardAgent
    from aerovyu.agents.security_compliance.code_reviewer import CodeReviewerAgent
    from aerovyu.agents.security_compliance.content_filter import ContentSecurityFilterAgent

    Path("config").mkdir(exist_ok=True)  # InjectionGuard needs config/ to exist

    ip_auditor = IPAuditorAgent("ip-auditor", bus, token_authority)
    launch(ip_auditor.run(), "ip-auditor")
    await stagger()

    cr_extractor = CleanRoomExtractorAgent("clean-room-extractor", bus, token_authority, ollama_worker=ollama_worker)
    launch(cr_extractor.run(), "clean-room-extractor")
    await stagger()

    cr_synthesizer = CleanRoomSynthesizerAgent("clean-room-synthesizer", bus, token_authority, ollama_worker=ollama_worker)
    launch(cr_synthesizer.run(), "clean-room-synthesizer")
    await stagger()

    vuln_patcher = VulnPatcherAgent("vuln-patcher", bus, token_authority, ollama_worker=ollama_worker)
    launch(vuln_patcher.run(), "vuln-patcher")
    await stagger()

    crypto_auditor = CryptoAuditorAgent("crypto-auditor", bus, token_authority, data_vault=data_vault)
    launch(crypto_auditor.run(), "crypto-auditor")
    await stagger()

    injection_guard = InjectionGuardAgent("injection-guard", bus, token_authority)
    launch(injection_guard.run(), "injection-guard")
    await stagger()

    code_reviewer = CodeReviewerAgent("code-reviewer", bus, token_authority, ollama_worker=ollama_worker)
    launch(code_reviewer.run(), "code-reviewer")
    await stagger()

    content_filter = ContentSecurityFilterAgent("agent-content-filter", bus, token_authority)
    launch(content_filter.run(), "agent-content-filter")
    await stagger()

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 5 – Quantitative & Finance
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Quantitative & Finance Guild…", extra={"component": "main"})

    from aerovyu.agents.quantitative_finance.math_solver import MathSolverAgent
    from aerovyu.agents.quantitative_finance.amortization import AmortizationAgent
    from aerovyu.agents.quantitative_finance.tax_compliance import TaxComplianceAgent
    from aerovyu.agents.quantitative_finance.stock_analyst import StockAnalystAgent

    math_solver = MathSolverAgent("math-solver", bus, token_authority)
    launch(math_solver.run(), "math-solver")
    await stagger()

    amortization = AmortizationAgent("amortization", bus, token_authority)
    launch(amortization.run(), "amortization")
    await stagger()

    tax_compliance = TaxComplianceAgent("tax-compliance", bus, token_authority)
    launch(tax_compliance.run(), "tax-compliance")
    await stagger()

    stock_analyst = StockAnalystAgent("stock-analyst", bus, token_authority, ollama_worker=ollama_worker)
    launch(stock_analyst.run(), "stock-analyst")
    await stagger()

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 6 – Engineering & Code
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Engineering & Code Guild…", extra={"component": "main"})

    from aerovyu.agents.engineering_code.coder_agent import CoderAgent
    from aerovyu.agents.engineering_code.architecture_coder import ArchitectureCoder
    from aerovyu.agents.engineering_code.minifier import Minifier
    from aerovyu.agents.engineering_code.qa_editor import QAEditor
    from aerovyu.agents.engineering_code.frontend_advisor import FrontendAdvisor

    coder_agent = CoderAgent("agent-coder", bus, token_authority, ollama_worker)
    launch(coder_agent.run(), "agent-coder")
    await stagger()

    arch_coder = ArchitectureCoder("agent-architect", bus, token_authority, ollama_worker)
    launch(arch_coder.run(), "agent-architect")
    await stagger()

    minifier = Minifier("agent-minifier", bus, token_authority)
    launch(minifier.run(), "agent-minifier")
    await stagger()

    qa_editor = QAEditor("agent-qa", bus, token_authority, ollama_worker)
    launch(qa_editor.run(), "agent-qa")
    await stagger()

    frontend_advisor = FrontendAdvisor("agent-frontend", bus, token_authority, ollama_worker)
    launch(frontend_advisor.run(), "agent-frontend")
    await stagger()

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 7 – Output & Docs
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Output & Docs Guild…", extra={"component": "main"})

    from aerovyu.agents.output_docs.doc_factory import DocFactoryAgent
    from aerovyu.agents.output_docs.multi_format_exporter import MultiFormatExporterAgent

    doc_factory = DocFactoryAgent("agent-doc-factory", bus, token_authority)
    launch(doc_factory.run(), "agent-doc-factory")
    await stagger()

    exporter = MultiFormatExporterAgent("agent-exporter", bus, token_authority)
    launch(exporter.run(), "agent-exporter")
    await stagger()

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 8 – Data Management
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Data Management Guild…", extra={"component": "main"})

    from aerovyu.agents.data_management.database_agent import DatabaseAgent

    db_agent = DatabaseAgent("agent-database", bus, token_authority, data_vault)
    launch(db_agent.run(), "agent-database")
    await stagger()

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 9 – Specialist
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Specialist Guild…", extra={"component": "main"})

    from aerovyu.agents.specialist.news_agent import NewsAgent
    from aerovyu.agents.specialist.reverse_engineering_agent import ReverseEngineeringAgent
    from aerovyu.agents.specialist.legal_agent import LegalAgent
    from aerovyu.agents.specialist.watchdog_agent import WatchdogAgent
    from aerovyu.agents.specialist.reminder_agent import ReminderAgent
    from aerovyu.agents.specialist.finance_agent import FinanceAgent

    news_agent = NewsAgent("agent-news", bus, token_authority, data_vault, ollama_worker)
    launch(news_agent.run(), "agent-news")
    await stagger()

    rev_agent = ReverseEngineeringAgent("agent-reverse-engineer", bus, token_authority)
    launch(rev_agent.run(), "agent-reverse-engineer")
    await stagger()

    legal_agent = LegalAgent("agent-legal", bus, token_authority, ollama_worker)
    launch(legal_agent.run(), "agent-legal")
    await stagger()

    watchdog_agent = WatchdogAgent("agent-watchdog", bus, token_authority)
    launch(watchdog_agent.run(), "agent-watchdog")
    await stagger()

    reminder_agent = ReminderAgent("agent-reminder", bus, token_authority)
    launch(reminder_agent.run(), "agent-reminder")
    await stagger()

    finance_agent = FinanceAgent("agent-finance", bus, token_authority)
    launch(finance_agent.run(), "agent-finance")
    await stagger()


    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 10 – Health (HealthBot)
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Health Guild…", extra={"component": "main"})

    from aerovyu.agents.orchestration.health_bot import HealthBotAgent

    health_bot = HealthBotAgent("agent-health-bot", bus, token_authority)
    launch(health_bot.run(), "agent-health-bot")
    await stagger()

    # ═══════════════════════════════════════════════════════════════════════════
    # GUILD 11 – UI (always start)
    # ═══════════════════════════════════════════════════════════════════════════
    logger.info("Booting Web UI Agent…", extra={"component": "main"})

    from aerovyu.agents.ui.web_ui_agent import WebUIAgent

    web_ui = WebUIAgent("agent-web-ui", bus, token_authority, data_vault, ollama_worker)
    launch(web_ui.run(), "agent-web-ui")
    await stagger()

    # ── Heartbeat loop ────────────────────────────────────────────────────────
    async def heartbeat_loop() -> None:
        try:
            await bus.register("system-monitor", ["interface.telegram"])
            monitor_queue = await bus.get_queue("system-monitor")
        except Exception as exc:
            logger.error(f"Heartbeat: failed to get queue: {exc}", extra={"component": "heartbeat"})
            return

        while True:
            try:
                await asyncio.sleep(60.0)
                token = token_authority.create_token(
                    session_id="system-monitor",
                    capabilities=["orchestrator.health"],
                    lifespan=60,
                    agent_id="system-monitor",
                )
                await bus.send_message("agent-health-bot", {
                    "sender": "system-monitor",
                    "receiver": "agent-health-bot",
                    "correlation_id": f"heartbeat-{int(time.time())}",
                    "token": token,
                    "type": "orchestrator.health",
                    "payload": {"action": "ping"},
                })
                await asyncio.wait_for(monitor_queue.get(), timeout=5.0)
                monitor_queue.task_done()
                SystemState.mark_healthy()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning(f"Heartbeat failed: {exc}", extra={"component": "heartbeat"})
                SystemState.mark_degraded()
                if SystemState.telegram_agent:
                    try:
                        await SystemState.telegram_agent._notify_all_whitelisted("⚠️ System under load…")
                    except Exception:
                        pass

    heartbeat_task = asyncio.create_task(heartbeat_loop(), name="heartbeat")

    # ── Live! ─────────────────────────────────────────────────────────────────
    agent_count = len(tasks)
    print(f"\n{'='*57}")
    print(f"  AeroVyu is LIVE – {agent_count} agents running.")
    print(f"  Dashboard:  http://127.0.0.1:8000")
    print(f"  Logs:       logs/kernel.log")
    print(f"  Press Ctrl+C to stop.")
    print(f"{'='*57}\n")
    logger.info(
        f"AeroVyu kernel live. {agent_count} tasks running. Dashboard: http://127.0.0.1:8000",
        extra={"component": "main"},
    )

    SystemState.mark_healthy()

    # ── Block until Ctrl+C ────────────────────────────────────────────────────
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _handle_signal():
        if not stop_event.is_set():
            stop_event.set()

    # Unix: register signal handlers on the event loop
    import signal as _signal
    try:
        loop.add_signal_handler(_signal.SIGINT, _handle_signal)
        loop.add_signal_handler(_signal.SIGTERM, _handle_signal)
    except (NotImplementedError, AttributeError):
        # Windows: asyncio does not support add_signal_handler;
        # KeyboardInterrupt will surface from asyncio.run() in the __main__ block.
        pass

    try:
        await stop_event.wait()
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass

    # ── Graceful shutdown ─────────────────────────────────────────────────────
    print("\nShutting down AeroVyu…")
    logger.info("Shutdown signal received. Beginning graceful shutdown…", extra={"component": "main"})

    heartbeat_task.cancel()

    # Cancel all agent tasks
    for t in tasks:
        t.cancel()

    # DatabaseAgent WAL checkpoint first
    if db_agent is not None:
        try:
            await asyncio.wait_for(db_agent.shutdown(), timeout=10.0)
            logger.info("DatabaseAgent WAL checkpoint complete.", extra={"component": "main"})
        except Exception as exc:
            logger.warning(f"DatabaseAgent shutdown error: {exc}", extra={"component": "main"})

    # Wait up to 15 s for all tasks
    try:
        await asyncio.wait_for(
            asyncio.gather(heartbeat_task, *tasks, return_exceptions=True),
            timeout=15.0,
        )
    except asyncio.TimeoutError:
        logger.warning("Shutdown timed out after 15 s – forcing exit.", extra={"component": "main"})

    print("AeroVyu shut down cleanly.")
    logger.info("AeroVyu kernel shut down cleanly.", extra={"component": "main"})


# ── Windows-compatible entry point ────────────────────────────────────────────
if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        # Raised on Windows when Ctrl+C is pressed before the event loop catches it
        print("\nAeroVyu shut down cleanly.")
    except AeroVyuError as exc:
        logging.getLogger("aerovyu").critical(f"Kernel Panic: {exc}", extra={"component": "main"})
        sys.exit(1)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        sys.exit(1)
