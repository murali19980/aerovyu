"""
aerovyu/live.py – AeroVyu Production Launcher
==============================================
Starts all agents with staggered delays, then blocks until Ctrl+C.
No demo sequences. Pure production boot.

Usage:
    python -m aerovyu.live
"""
import asyncio
import os
import sys
import time
import logging
from pathlib import Path
from typing import Optional

# ── Stdlib encoding fix ───────────────────────────────────────────────────
try:
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    pass

# ── Core imports ──────────────────────────────────────────────────────────
from aerovyu.core.config_loader import get_config
from aerovyu.core.exceptions import AeroVyuError
from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core.encryption import DataVault
from aerovyu.core.ollama_worker import OllamaWorker
from aerovyu.core.ollama_proxy import OllamaProxy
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

PROJECT_ROOT = Path(__file__).resolve().parent.parent


async def main() -> None:
    # ── Configuration & Logging ──────────────────────────────────────────
    config = get_config()
    log_file = PROJECT_ROOT / "logs" / "kernel.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)

    # Use standard logging (no non-existent setup_logger)
    logging.basicConfig(
        level=getattr(logging, config.get("log_level", "INFO").upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(str(log_file)),
            logging.StreamHandler(sys.stderr),
        ],
    )
    logger = logging.getLogger("aerovyu")

    print(BANNER)
    logger.info("AeroVyu Production Kernel booting…")

    # ── Key paths ────────────────────────────────────────────────────────
    keys_dir = Path(config["keys_dir"])  # correct key name
    private_key_path = keys_dir / "private_key.pem"
    public_key_path = keys_dir / "public_key.pem"
    vault_key_path = keys_dir / "vault.key"

    # ── Core infrastructure ──────────────────────────────────────────────
    logger.info("Initialising TokenAuthority…")
    token_authority = TokenAuthority(private_key_path, public_key_path)

    logger.info("Initialising DataVault…")
    data_vault = DataVault(vault_key_path)

    logger.info("Initialising MessageBus…")
    bus = MessageBus()  # No queue_size parameter

    logger.info("Initialising OllamaWorker + OllamaProxy…")
    Path("logs").mkdir(exist_ok=True)
    ollama_worker = OllamaWorker(model_name=config.get("ollama_model", "phi3:mini"))
    ollama_proxy = OllamaProxy(ollama_worker, audit_log_path="logs/ollama_audit.jsonl")

    # ── Collect all asyncio tasks ────────────────────────────────────────
    tasks: list[asyncio.Task] = []
    db_agent = None
    web_ui = None

    def launch(coro, name: str) -> asyncio.Task:
        t = asyncio.create_task(coro, name=name)
        tasks.append(t)
        return t

    async def stagger() -> None:
        await asyncio.sleep(0.2)

    # ── OllamaWorker ─────────────────────────────────────────────────────
    launch(ollama_worker.run(), "ollama-worker")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 1 – Orchestration
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Orchestration Guild…")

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

    launch(SupervisorAgent("agent-supervisor", bus, token_authority, data_vault).run(), "agent-supervisor")
    await stagger()
    launch(TaskFragmenterAgent("agent-task-fragmenter", bus, token_authority).run(), "agent-task-fragmenter")
    await stagger()
    launch(ContextAggregatorAgent("agent-context-aggregator", bus, token_authority).run(), "agent-context-aggregator")
    await stagger()
    launch(ConfidenceAgent("agent-confidence", bus, token_authority).run(), "agent-confidence")
    await stagger()
    launch(SkillsAgent("agent-skills", bus, token_authority, ollama_proxy).run(), "agent-skills")
    await stagger()
    launch(KernelAuditorAgent("agent-kernel-auditor", bus, token_authority).run(), "agent-kernel-auditor")
    await stagger()
    launch(SchedulerAgent("agent-scheduler", bus, token_authority).run(), "agent-scheduler")
    await stagger()
    launch(BenchmarkAgent("agent-benchmark", bus, token_authority).run(), "agent-benchmark")
    await stagger()
    launch(WorkingMemoryAgent("agent-memory", bus, token_authority, data_vault).run(), "agent-memory")
    await stagger()
    launch(WikiSyncAgent("agent-wiki-sync", bus, token_authority).run(), "agent-wiki-sync")
    await stagger()
    launch(AgentSpawner("agent-spawner", bus, token_authority).run(), "agent-spawner")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 2 – Data Intake
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Data Intake Guild…")

    from aerovyu.agents.data_intake.proxy_agent import ProxyAgent
    from aerovyu.agents.data_intake.web_scraper import WebScraperAgent
    from aerovyu.agents.data_intake.context_cleanser import ContextCleanserAgent
    from aerovyu.agents.data_intake.translator import TranslatorAgent
    from aerovyu.agents.data_intake.ocr_agent import OCRAgent
    from aerovyu.agents.data_intake.voice_agent import VoiceAgent
    from aerovyu.agents.data_intake.newsletter_agent import NewsletterAgent

    launch(ProxyAgent("agent-proxy", bus, token_authority).run(), "agent-proxy")
    await stagger()
    launch(WebScraperAgent("agent-web-scraper", bus, token_authority, proxy_agent="agent-proxy").run(), "agent-web-scraper")
    await stagger()
    launch(ContextCleanserAgent("agent-context-cleanser", bus, token_authority).run(), "agent-context-cleanser")
    await stagger()
    launch(TranslatorAgent("agent-translator", bus, token_authority, ollama_worker=ollama_worker).run(), "agent-translator")
    await stagger()
    launch(OCRAgent("agent-ocr", bus, token_authority, ollama_worker=ollama_worker).run(), "agent-ocr")
    await stagger()
    launch(VoiceAgent("agent-voice", bus, token_authority, ollama_worker=ollama_worker).run(), "agent-voice")
    await stagger()
    launch(NewsletterAgent("agent-newsletter", bus, token_authority, data_vault=data_vault, ollama_worker=ollama_worker).run(), "agent-newsletter")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 3 – Telegram Interface
    # ═════════════════════════════════════════════════════════════════════
    tg_token = os.environ.get("AEROVYU_TELEGRAM_TOKEN") or os.environ.get("AEROVYU_TELEGRAM_TOKEN_ENC")
    if tg_token:
        logger.info("Booting TelegramAgent…")
        from aerovyu.agents.telegram.telegram_agent import TelegramAgent
        telegram_agent = TelegramAgent("agent-telegram", bus, token_authority, data_vault)
        launch(telegram_agent.run(), "agent-telegram")
        SystemState.telegram_agent = telegram_agent
        await stagger()
    else:
        logger.warning("AEROVYU_TELEGRAM_TOKEN not set – TelegramAgent will not start.")

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 4 – Security & Compliance
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Security & Compliance Guild…")

    from aerovyu.agents.security_compliance.ip_auditor import IPAuditorAgent
    from aerovyu.agents.security_compliance.clean_room_extractor import CleanRoomExtractorAgent
    from aerovyu.agents.security_compliance.clean_room_synthesizer import CleanRoomSynthesizerAgent
    from aerovyu.agents.security_compliance.vuln_patcher import VulnPatcherAgent
    from aerovyu.agents.security_compliance.crypto_auditor import CryptoAuditorAgent
    from aerovyu.agents.security_compliance.injection_guard import InjectionGuardAgent
    from aerovyu.agents.security_compliance.code_reviewer import CodeReviewerAgent
    from aerovyu.agents.security_compliance.content_filter import ContentSecurityFilterAgent

    Path("config").mkdir(exist_ok=True)

    launch(IPAuditorAgent("ip-auditor", bus, token_authority).run(), "ip-auditor")
    await stagger()
    launch(CleanRoomExtractorAgent("clean-room-extractor", bus, token_authority, ollama_worker=ollama_worker).run(), "clean-room-extractor")
    await stagger()
    launch(CleanRoomSynthesizerAgent("clean-room-synthesizer", bus, token_authority, ollama_worker=ollama_worker).run(), "clean-room-synthesizer")
    await stagger()
    launch(VulnPatcherAgent("vuln-patcher", bus, token_authority, ollama_worker=ollama_worker).run(), "vuln-patcher")
    await stagger()
    launch(CryptoAuditorAgent("crypto-auditor", bus, token_authority, data_vault=data_vault).run(), "crypto-auditor")
    await stagger()
    launch(InjectionGuardAgent("injection-guard", bus, token_authority).run(), "injection-guard")
    await stagger()
    launch(CodeReviewerAgent("code-reviewer", bus, token_authority, ollama_worker=ollama_worker).run(), "code-reviewer")
    await stagger()
    launch(ContentSecurityFilterAgent("agent-content-filter", bus, token_authority).run(), "agent-content-filter")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 5 – Quantitative & Finance
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Quantitative & Finance Guild…")

    from aerovyu.agents.quantitative_finance.math_solver import MathSolverAgent
    from aerovyu.agents.quantitative_finance.amortization import AmortizationAgent
    from aerovyu.agents.quantitative_finance.tax_compliance import TaxComplianceAgent
    from aerovyu.agents.quantitative_finance.stock_analyst import StockAnalystAgent

    launch(MathSolverAgent("math-solver", bus, token_authority).run(), "math-solver")
    await stagger()
    launch(AmortizationAgent("amortization", bus, token_authority).run(), "amortization")
    await stagger()
    launch(TaxComplianceAgent("tax-compliance", bus, token_authority).run(), "tax-compliance")
    await stagger()
    launch(StockAnalystAgent("stock-analyst", bus, token_authority, ollama_worker=ollama_worker).run(), "stock-analyst")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 6 – Engineering & Code
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Engineering & Code Guild…")

    from aerovyu.agents.engineering_code.coder_agent import CoderAgent
    from aerovyu.agents.engineering_code.architecture_coder import ArchitectureCoder
    from aerovyu.agents.engineering_code.minifier import Minifier
    from aerovyu.agents.engineering_code.qa_editor import QAEditor
    from aerovyu.agents.engineering_code.frontend_advisor import FrontendAdvisor

    launch(CoderAgent("agent-coder", bus, token_authority, ollama_worker).run(), "agent-coder")
    await stagger()
    launch(ArchitectureCoder("agent-architect", bus, token_authority, ollama_worker).run(), "agent-architect")
    await stagger()
    launch(Minifier("agent-minifier", bus, token_authority).run(), "agent-minifier")
    await stagger()
    launch(QAEditor("agent-qa", bus, token_authority, ollama_worker).run(), "agent-qa")
    await stagger()
    launch(FrontendAdvisor("agent-frontend", bus, token_authority, ollama_worker).run(), "agent-frontend")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 7 – Output & Docs
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Output & Docs Guild…")

    from aerovyu.agents.output_docs.doc_factory import DocFactoryAgent
    from aerovyu.agents.output_docs.multi_format_exporter import MultiFormatExporterAgent

    launch(DocFactoryAgent("agent-doc-factory", bus, token_authority).run(), "agent-doc-factory")
    await stagger()
    launch(MultiFormatExporterAgent("agent-exporter", bus, token_authority).run(), "agent-exporter")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 8 – Data Management
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Data Management Guild…")

    from aerovyu.agents.data_management.database_agent import DatabaseAgent

    db_agent = DatabaseAgent("agent-database", bus, token_authority, data_vault)
    launch(db_agent.run(), "agent-database")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 9 – Specialist
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Specialist Guild…")

    from aerovyu.agents.specialist.news_agent import NewsAgent
    from aerovyu.agents.specialist.reverse_engineering_agent import ReverseEngineeringAgent
    from aerovyu.agents.specialist.legal_agent import LegalAgent
    from aerovyu.agents.specialist.watchdog_agent import WatchdogAgent

    launch(NewsAgent("agent-news", bus, token_authority, data_vault, ollama_worker=ollama_worker).run(), "agent-news")
    await stagger()
    launch(ReverseEngineeringAgent("agent-reverse-engineer", bus, token_authority).run(), "agent-reverse-engineer")
    await stagger()
    launch(LegalAgent("agent-legal", bus, token_authority, ollama_worker).run(), "agent-legal")
    await stagger()
    launch(WatchdogAgent("agent-watchdog", bus, token_authority).run(), "agent-watchdog")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 10 – Health (HealthBot)
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Health Guild…")

    from aerovyu.agents.orchestration.health_bot import HealthBotAgent

    health_bot = HealthBotAgent("agent-health-bot", bus, token_authority)
    launch(health_bot.run(), "agent-health-bot")
    await stagger()

    # ═════════════════════════════════════════════════════════════════════
    # GUILD 11 – UI (always start)
    # ═════════════════════════════════════════════════════════════════════
    logger.info("Booting Web UI Agent…")

    from aerovyu.agents.ui.web_ui_agent import WebUIAgent

    web_ui = WebUIAgent("agent-web-ui", bus, token_authority, data_vault, ollama_worker)
    launch(web_ui.run(), "agent-web-ui")
    await stagger()

    # ── Heartbeat loop ──────────────────────────────────────────────────
    async def heartbeat_loop() -> None:
        try:
            await bus.register("system-monitor", ["orchestrator.health"])
            monitor_queue = await bus.get_queue("system-monitor")
        except Exception as exc:
            logger.error(f"Heartbeat: failed to get queue: {exc}")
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
                logger.warning(f"Heartbeat failed: {exc}")
                SystemState.mark_degraded()
                if hasattr(SystemState, "telegram_agent") and SystemState.telegram_agent:
                    try:
                        await SystemState.telegram_agent._notify_all_whitelisted("⚠️ System under load…")
                    except Exception:
                        pass

    heartbeat_task = asyncio.create_task(heartbeat_loop(), name="heartbeat")

    # ── Live! ───────────────────────────────────────────────────────────
    agent_count = len(tasks)
    print(f"\n{'='*57}")
    print(f"  AeroVyu is LIVE – {agent_count} agents running.")
    print(f"  Dashboard:  http://127.0.0.1:8000")
    print(f"  Logs:       logs/kernel.log")
    print(f"  Press Ctrl+C to stop.")
    print(f"{'='*57}\n")
    logger.info(f"AeroVyu kernel live. {agent_count} tasks running. Dashboard: http://127.0.0.1:8000")

    SystemState.mark_healthy()

    # ── Block until Ctrl+C ──────────────────────────────────────────────
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _handle_signal():
        if not stop_event.is_set():
            stop_event.set()

    try:
        loop.add_signal_handler(__import__("signal").SIGINT, _handle_signal)
        loop.add_signal_handler(__import__("signal").SIGTERM, _handle_signal)
    except (NotImplementedError, AttributeError):
        pass

    try:
        await stop_event.wait()
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass

    # ── Graceful shutdown ───────────────────────────────────────────────
    print("\nShutting down AeroVyu…")
    logger.info("Shutdown signal received. Beginning graceful shutdown…")

    heartbeat_task.cancel()

    for t in tasks:
        t.cancel()

    if db_agent is not None:
        try:
            await asyncio.wait_for(db_agent.shutdown(), timeout=10.0)
            logger.info("DatabaseAgent WAL checkpoint complete.")
        except Exception as exc:
            logger.warning(f"DatabaseAgent shutdown error: {exc}")

    try:
        await asyncio.wait_for(
            asyncio.gather(heartbeat_task, *tasks, return_exceptions=True),
            timeout=15.0,
        )
    except asyncio.TimeoutError:
        logger.warning("Shutdown timed out after 15s – forcing exit.")

    print("AeroVyu shut down cleanly.")
    logger.info("AeroVyu kernel shut down cleanly.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nAeroVyu shut down cleanly.")
    except AeroVyuError as exc:
        logging.getLogger("aerovyu").critical(f"Kernel Panic: {exc}")
        sys.exit(1)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        sys.exit(1)