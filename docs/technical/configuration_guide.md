# ⚙️ AeroVyu Configuration Guide

AeroVyu is highly customizable through a central YAML configuration file and environment variables.

---

## 📁 1. Config: `config/kernel.yaml`

AeroVyu parses `config/kernel.yaml` at runtime. Below are the key configuration properties and their system defaults:

```yaml
# Core Server Configuration
keys_dir_path: "keys/"                 # Directory storing RSA PEM keys and GCM secret keys.
bus_queue_size: 100                    # Maximum depth of message queues per registered agent.
web_ui_port: 8000                     # Listening port for FastAPI dashboard server.

# Database Configuration
db_path: "data/index.db"               # Main SQLite index file storage location.

# Models Routing Configuration
models:
  primary: "phi3:mini"                 # Primary local inference model used by coder & analyzers.
  fallback: "phi4-mini:latest"         # Fallback model when primary fails or is offline.
  vision: "granite-vision:latest"     # Model utilized by OCRAgent for handwriting descriptions.
```

---

## 🔐 2. Environment Variables

AeroVyu reads the following variables from your shell environment or a `.env` file:

| Variable Name | Required | Default | Description |
| :--- | :---: | :---: | :--- |
| `AEROVYU_TELEGRAM_TOKEN` | Yes | *None* | Plaintext Telegram Bot Token from BotFather. |
| `AEROVYU_TELEGRAM_TOKEN_ENC` | No | *None* | Cryptographically encrypted (AES-GCM) Telegram Bot Token (highly recommended). |
| `AEROVYU_TELEGRAM_WHITELIST` | Yes | *None* | Comma-separated list of whitelisted Telegram User IDs. |
| `AEROVYU_TELEGRAM_WHITELIST_ENC` | No | *None* | Cryptographically encrypted (AES-GCM) whitelist list (highly recommended). |
| `AEROVYU_ADMIN_USER_IDS` | Yes | *None* | Comma-separated list of Telegram User IDs granted full administrative rights. |
| `AEROVYU_FAMILY_USER_IDS` | Yes | *None* | Comma-separated list of Telegram User IDs granted family-tier permissions. |
| `AEROVYU_SKILLS_DIR` | No | `skills/` | Path to the cognitive `SKILL.md` markdown rules folder. |
| `AEROVYU_WEB_UI_ENABLED` | No | `0` | Set to `1` to run the localhost FastAPI dashboard server. |

---

## 📝 3. Environment Template `.env`

Copy this template to a file named `.env` in your project root to run locally:

```env
# Credentials & API Tokens
AEROVYU_TELEGRAM_TOKEN=1234567890:ABCdefGhIJKlmNoPQRsTUVwxyZ
AEROVYU_TELEGRAM_WHITELIST=11223344,55667788

# Access Control Roles
AEROVYU_ADMIN_USER_IDS=11223344
AEROVYU_FAMILY_USER_IDS=55667788

# Folders & UI Settings
AEROVYU_SKILLS_DIR=E:\AeroVyu\skills
AEROVYU_WEB_UI_ENABLED=1
```

---

## 🤖 4. Local Ollama Configuration

AeroVyu expects Ollama to be running on standard port `http://127.0.0.1:11434`.

### Required Models Setup:
1. **Primary Model**: Make sure to pull `phi3:mini`:
   ```bash
   ollama pull phi3:mini
   ```
2. **Fallback Model**: Pull `phi4-mini:latest` (or your chosen fallback):
   ```bash
   ollama pull phi4-mini:latest
   ```
3. **Vision Model**: Pull `granite-vision:latest` for handwriting OCR fallback descriptions:
   ```bash
   ollama pull granite-vision:latest
   ```
