# 🗺️ AeroVyu Agent Map

This map catalog lists all 33 active cognitive agents across the 10 functional guilds in the AeroVyu multi-agent system.

---

## 🏛️ Cognitive Guild Agents Matrix

| Agent Class Name | File Path | Guild | Capability Claim | Description | Has Wiki | Test File |
| :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| **HealthBotAgent** | `orchestrator/health_bot.py` | Orchestration | `orchestrator.health` | Monitors core event loop viability. | No | `test_phase14.py` |
| **SkillsAgent** | `orchestrator/skills.py` | Orchestration | `orchestrator.skills` | Dynamic skill loader and biasing loop. | Yes | `test_phase14.py` |
| **TaskFragmenterAgent** | `orchestrator/task_fragmenter.py` | Orchestration | `orchestrator.fragment` | Splits complex goals into discrete tasks. | Yes | `test_phase12.py` |
| **WorkingMemoryAgent** | `orchestrator/working_memory_agent.py` | Orchestration | `orchestrator.memory` | Short-term key-value operational memory. | Yes | `test_phase12.py` |
| **WikiSyncAgent** | `orchestrator/wiki_sync.py` | Orchestration | `orchestrator.wiki_sync` | Automatically registers and maps wiki entries. | No | `test_phase12.py` |
| **ContextAggregatorAgent** | `orchestrator/context_aggregator.py` | Orchestration | `orchestrator.aggregate` | Consolidates output and logs discrepancies. | Yes | `test_phase12.py` |
| **AgentSpawner** | `orchestrator/agent_spawner.py` | Orchestration | `orchestrator.spawn` | dynamic pipeline to spawn new agents. | Yes | `test_phase13.py` |
| **WebScraperAgent** | `data_intake/web_scraper.py` | Data Intake | `data.scrape` | Scrapes public pages with domain blocklists. | Yes | `test_phase13.py` |
| **ContextCleanserAgent** | `data_intake/context_cleanser.py` | Data Intake | `data.cleanse` | Sanitizes markdown markup and script leaks. | Yes | `test_phase1.py` |
| **TranslatorAgent** | `data_intake/translator.py` | Data Intake | `data.translate` | Multi-lingual translation with offline fallbacks. | Yes | `test_phase14.py` |
| **OCRAgent** | `data_intake/ocr_agent.py` | Data Intake | `data.ocr` | OCR scan with `--psm 6` handwriting fallbacks. | Yes | `test_phase14.py` |
| **TelegramAgent** | `telegram/telegram_agent.py` | Telegram | `interface.telegram` | Telegram updates polling interface. | No | `test_phase14.py` |
| **IPAuditorAgent** | `security_compliance/ip_auditor.py` | Security | `compliance.ip_audit` | Logs restrictive licensing and quarantines files. | Yes | `test_phase5.py` |
| **CleanRoomExtractorAgent** | `security_compliance/clean_room_extractor.py` | Security | `compliance.clean_room_extract` | Filters proprietary clean-room specifications. | Yes | `test_phase5.py` |
| **CleanRoomSynthesizerAgent** | `security_compliance/clean_room_synthesizer.py` | Security | `compliance.clean_room_synthesize` | Generates non-restrictive code synthesis. | Yes | `test_phase5.py` |
| **VulnPatcherAgent** | `security_compliance/vuln_patcher.py` | Security | `compliance.vuln_patch` | Patches subprocess commands and file links. | Yes | `test_phase5.py` |
| **CryptoAuditorAgent** | `security_compliance/crypto_auditor.py` | Security | `compliance.crypto_audit` | Scans credentials and handles entropy audits. | Yes | `test_phase5.py` |
| **InjectionGuardAgent** | `security_compliance/injection_guard.py` | Security | `compliance.injection_guard` | Gathers heuristics to block LLM injections. | Yes | `test_phase5.py` |
| **CodeReviewerAgent** | `security_compliance/code_reviewer.py` | Security | `compliance.code_review` | Evaluates syntax safety on staging scripts. | Yes | `test_phase5.py` |
| **ContentSecurityFilterAgent** | `security_compliance/content_filter.py` | Security | `compliance.content_filter` | Intercepts outputs for offensive word leakage. | Yes | `test_phase13.py` |
| **MathSolverAgent** | `quantitative_finance/math_solver.py` | Finance | `quant.math` | Safe evaluations on math arithmetic inputs. | Yes | `test_phase6.py` |
| **AmortizationAgent** | `quantitative_finance/amortization.py` | Finance | `quant.amortization` | Generates amortization schedules and EMI values. | Yes | `test_phase6.py` |
| **TaxComplianceAgent** | `quantitative_finance/tax_compliance.py` | Finance | `quant.tax` | Computes regional taxes (GST and Federal rates). | Yes | `test_phase6.py` |
| **StockAnalystAgent** | `quantitative_finance/stock_analyst.py` | Finance | `quant.stock` | Computes RSI, volatility, and live prices. | Yes | `test_phase6.py` |
| **CoderAgent** | `engineering_code/coder_agent.py` | Engineering | `engineering.code` | Synthesizes Python methods and scripts. | Yes | `test_phase7.py` |
| **ArchitectureCoder** | `engineering_code/architecture_coder.py` | Engineering | `engineering.architect` | Standardizes layout boilerplates for agents. | Yes | `test_phase7.py` |
| **Minifier** | `engineering_code/minifier.py` | Engineering | `engineering.minify` | Custom minifications on AST structural nodes. | Yes | `test_phase7.py` |
| **QAEditor** | `engineering_code/qa_editor.py` | Engineering | `engineering.qa` | Edits technical summaries and documents. | Yes | `test_phase7.py` |
| **FrontendAdvisor** | `engineering_code/frontend_advisor.py` | Engineering | `engineering.frontend` | Advises on modern layouts and CSS parameters. | Yes | `test_phase7.py` |
| **DocFactoryAgent** | `output_docs/doc_factory.py` | Output Docs | `output.doc_factory` | Assembles markdown report fragments safely. | Yes | `test_phase14.py` |
| **MultiFormatExporterAgent** | `output_docs/multi_format_exporter.py` | Output Docs | `output.exporter` | Converts Markdown drafts to PDF, CSV, and PPTX. | Yes | `test_phase14.py` |
| **DatabaseAgent** | `data_management/database_agent.py` | Data | `storage.database` | SQLite database read, write, and index routines. | Yes | `test_phase9.py` |
| **NewsAgent** | `specialist/news_agent.py` | Specialist | `specialist.news` | Scrapes public feeds for newsletter briefings. | Yes | `test_phase10.py` |
| **ReverseEngineerAgent** | `specialist/reverse_engineer.py` | Specialist | `specialist.rev_eng` | Explains compiled executables and binaries. | Yes | `test_phase10.py` |
| **LegalAgent** | `specialist/legal_agent.py` | Specialist | `specialist.legal` | Reviews local laws with Advocates Act safeguards. | Yes | `test_phase10.py` |
| **WatchdogAgent** | `specialist/watchdog.py` | Specialist | `specialist.watchdog` | Restarts failing containers and logs heartbeats. | Yes | `test_phase10.py` |
| **WebUIAgent** | `ui/web_ui_agent.py` | UI Guild | `interface.web` | Dashboard API and web view rendering endpoint. | No | `test_phase11.py` |
