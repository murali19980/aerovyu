# 🦅 AeroVyu — Local-First Sovereign Multi-Agent AI System

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue?logo=python&logoColor=white" />
  <img src="https://img.shields.io/badge/Tests-305%20passing-brightgreen?logo=pytest" />
  <img src="https://img.shields.io/badge/License-MIT-yellow.svg" />
  <img src="https://img.shields.io/badge/Deps-stdlib%20only-purple" />
  <img src="https://img.shields.io/badge/Platform-Local%20%7C%20Offline-orange" />
</p>

> **AeroVyu** is a privacy-first, offline-capable multi-agent cognitive architecture.  
> It runs entirely on your own hardware — no cloud APIs, no telemetry, no vendor lock-in.

---

## ✨ What Is AeroVyu?

AeroVyu coordinates **30+ specialized AI agents** across **10 functional guilds** via a thread-safe, priority-capable async `MessageBus`. Each agent holds cryptographically-scoped JWT capabilities so they can only access exactly what they need — nothing more.

The system is designed for families, solo developers, and small teams who want an intelligent assistant that:
- **Never sends your data off-device**
- **Survives internet outages** (offline translation, local LLM)
- **Self-heals** via circuit breakers and automatic error recovery
- **Integrates with Telegram** for a mobile-friendly interface

---

## 🏛️ Architecture at a Glance

```
┌──────────────────────────────────────────────────────────────────┐
│                         AeroVyu Kernel                           │
│                                                                  │
│  Telegram Bot  ←──→  MessageBus (async priority queue)          │
│  Web Dashboard ←──→     │                                        │
│                         ▼                                        │
│           ┌─────────────────────────────┐                        │
│           │       Guild Agents (30+)    │                        │
│           │  ┌─────────────────────┐   │                        │
│           │  │  Orchestration      │   │  Supervisor, ErrorCatcher│
│           │  │  Data Intake        │   │  OCR, Translator, Voice  │
│           │  │  Data Management    │   │  Database, Backup        │
│           │  │  Security           │   │  Crypto, Vuln, Guard     │
│           │  │  Engineering        │   │  CodeReview, Diagrams    │
│           │  │  Quantitative       │   │  StockAnalysis, Finance  │
│           │  │  Output & Docs      │   │  PDF, DocFactory         │
│           │  │  Specialist         │   │  News, Reminder, Legal   │
│           │  │  Telegram           │   │  Commands, Intent        │
│           │  │  UI                 │   │  Web Dashboard           │
│           │  └─────────────────────┘   │                        │
│           └─────────────────────────────┘                        │
│                         │                                        │
│              AES-256-GCM Data Vault   JWT TokenAuthority         │
└──────────────────────────────────────────────────────────────────┘
```

---

## 🚀 Key Features

| Category | Capability |
|----------|-----------|
| 🔒 **Security** | JWT capability-scoped tokens, AES-256-GCM vault, CSRF protection, dashboard PIN lock |
| 🤖 **Agents** | 30+ agents across 10 guilds, hot-swappable, circuit-breaker protected |
| 📱 **Telegram** | Full bot with inline keyboards, voice note archive, medication reminders, language preferences |
| 🌐 **Web UI** | CSP-hardened localhost dashboard, voice notes player, backup health stats, feed monitor |
| 📰 **News** | Multi-source RSS digest, region/topic routing, silent feed health checker with admin alerts |
| 💊 **Reminders** | Recurring and one-shot reminders; dedicated medication reminder creation with 7-day scheduling |
| 💾 **Backups** | Encrypted incremental backups, 5-file retention, health reporting, `last_successful_backup.txt` |
| 🌍 **Translation** | Online (Telegram translate API) + offline TeluguPhraseEngine with 309+ phrase pairs |
| 📄 **Documents** | RSA-SHA256 signed PDFs conforming to Indian Evidence Act Section 65B |
| 📈 **Finance** | Loan EMI calculator, income tax estimator (Indian FY 2025-26 regime) |
| 🧠 **Local LLM** | Optional Ollama integration — all AI runs on your machine |
| 🔍 **Feed Health** | Proactive RSS monitoring, HEAD→GET fallback, Telegram alert on 3+ consecutive failures |

---

## 🛠️ Quick Start

### Prerequisites

- **Python 3.11+**
- Optional: [Ollama](https://ollama.ai) for local LLM support
- Optional: [Whisper CLI](https://github.com/openai/whisper) for voice transcription

### 1. Clone & Install

```bash
git clone https://github.com/murali19980/aerovyu.git
cd aerovyu
pip install -r requirements.txt
```

Dependencies are intentionally minimal — only `cryptography`, `pyjwt`, `python-dotenv`, and `fastapi`/`uvicorn` for the web UI.

### 2. Configure Environment

Copy the sample config and fill in your values:

```bash
cp config/.env.example config/.env
```

```env
# ── Core ──────────────────────────────────────────────
AEROVYU_TELEGRAM_TOKEN=your_telegram_bot_token_here
AEROVYU_TELEGRAM_WHITELIST=123456789,987654321
AEROVYU_ADMIN_USER_IDS=123456789
AEROVYU_FAMILY_USER_IDS=987654321
AEROVYU_SKILLS_DIR=E:\AeroVyu\skills

# ── Web UI ─────────────────────────────────────────────
AEROVYU_WEB_UI_ENABLED=1
AEROVYU_DASHBOARD_PIN=           # leave blank to disable PIN

# ── Feed Health ────────────────────────────────────────
AEROVYU_FEED_CHECK_HOURS=6       # how often to check RSS feeds

# ── Voice Notes ────────────────────────────────────────
AEROVYU_VOICE_RETENTION_DAYS=30  # auto-delete voice files after N days
AEROVYU_WHISPER_BIN=             # path to whisper CLI (optional)

# ── Email ──────────────────────────────────────────────
AEROVYU_EMAIL_ENABLED=0
```

### 3. Run

```bash
python -m aerovyu.main
```

- **Web Dashboard**: [http://127.0.0.1:8000](http://127.0.0.1:8000)
- **Telegram**: Send `/start` to your bot

---

## 📱 Telegram Commands

| Command | Description |
|---------|-------------|
| `/start` | Welcome message + quick-action keyboard |
| `/news` | Today's AI & world news digest |
| `/status` | System health + agent roster |
| `/settings` | Language & output mode toggles |
| `/translate <text>` | Translate text to your preferred language |
| `/backup` | Trigger an encrypted backup |
| `/backup_health` | Show backup stats (admin only) |
| `/force_reset <agent>` | Reset a circuit breaker (admin only) |
| `/med <drug> <dose> <schedule>` | Schedule a 7-day medication reminder |
| `/med list` | List active medication reminders |
| `/med cancel <id>` | Cancel a medication reminder |
| `/remind <time> <message>` | Set a one-shot or recurring reminder |
| `/emi <principal> <rate> <months>` | Loan EMI calculator |
| `/tax <income> <regime>` | Indian income tax estimator |
| `/mydata` | See your stored records |
| `/delete` | Purge all your data |
| `/accept_disclaimer` | Accept legal tool disclaimer |
| `/disclaimer_status` | Check disclaimer acceptance |

---

## 🧪 Testing

305 tests, all passing:

```bash
python -m pytest tests/ -q
```

Run specific phase suites:

```bash
python -m pytest tests/test_phase3_expansion.py   # Feed health, backup, finance, voice
python -m pytest tests/test_phase4.py             # Telegram commands, intent parsing
python -m pytest tests/test_phase14.py            # Security hardening
python -m pytest tests/test_phase14_e2e.py        # End-to-end integration
```

---

## 🗂️ Project Structure

```
AeroVyu/
├── aerovyu/
│   ├── agents/
│   │   ├── orchestration/      # Supervisor, ErrorCatcher, SkillsAgent, ContextAggregator
│   │   ├── data_intake/        # OCR, Translator, Voice, Newsletter
│   │   ├── data_management/    # DatabaseAgent, DataVault
│   │   ├── security_compliance/# CryptoAuditor, VulnPatcher, InjectionGuard, CodeReviewer
│   │   ├── engineering_code/   # SVG Diagrams, Scaffolder
│   │   ├── quantitative_finance/# StockAnalysis, FinanceAgent
│   │   ├── output_docs/        # DocFactory, MultiFormatExporter
│   │   ├── specialist/         # NewsAgent, ReminderAgent, LegalAgent
│   │   ├── telegram/           # TelegramAgent, IntentParser
│   │   └── ui/                 # WebUIAgent
│   ├── core/
│   │   ├── bus.py              # Async MessageBus
│   │   ├── security.py         # TokenAuthority, AuthGateway
│   │   ├── circuit_breaker.py  # Self-healing circuit breaker
│   │   ├── data_vault.py       # AES-256-GCM vault
│   │   ├── ollama_worker.py    # Local LLM worker
│   │   └── system_state.py     # Global boot state
│   └── web/                    # Dashboard HTML/CSS/JS
├── config/
│   └── .env                    # Your secrets (never committed)
├── tests/                      # 305+ pytest tests
├── skills/                     # Dynamic SKILL.md classifiers
├── docs/technical/             # Architecture, Agent Map, Config guides
├── requirements.txt
├── watchdog.py                 # Process watchdog / auto-restart
└── README.md
```

---

## 🔒 Security Notes

- The `config/.env` file and `keys/` directory are **git-ignored** and must never be committed.
- On first run, a 256-bit AES recovery key is displayed in the Web UI — **save it offline immediately**.
- The Web UI binds strictly to `127.0.0.1` (localhost only).
- All inter-agent JWTs are scoped to specific capability strings and expire in ≤60 seconds.

---

## 🤝 Contributing

1. Fork the repo
2. Create a feature branch: `git checkout -b feat/my-feature`
3. Add tests for any new agents or capabilities
4. Run `python -m pytest tests/ -q` — all 305 must pass
5. Open a Pull Request

---

## 📄 License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE) for details.

---

## 👤 Author

**Murali** · [github.com/murali19980](https://github.com/murali19980)

Built with ❤️ for family-friendly, privacy-first AI.
