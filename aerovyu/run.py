"""
AeroVyu – Production Launcher (Debug v2)
Loads .env, starts Telegram + Health Bot, NEVER shuts down on its own.
DEBUG-level logging shows every incoming Telegram message.
"""

import asyncio
import logging
import os
import json
from pathlib import Path

# ── Load .env ───────────────────────────────────────────────────────────
from dotenv import load_dotenv
PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_ROOT / "config" / ".env"
if ENV_PATH.exists():
    load_dotenv(ENV_PATH)
    print(f".env loaded from {ENV_PATH}")
else:
    print(f"WARNING: .env not found at {ENV_PATH}")

from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core.encryption import DataVault
from aerovyu.core.ollama_worker import OllamaWorker
from aerovyu.core.ollama_proxy import OllamaProxy
from aerovyu.agents.telegram.telegram_agent import TelegramAgent
from aerovyu.agents.orchestration.health_bot import HealthBotAgent

logger = logging.getLogger("aerovyu.production")


async def main():
    # 1. Keys
    keys_dir = PROJECT_ROOT / "keys"
    keys_dir.mkdir(exist_ok=True)

    private_key_path = keys_dir / "private_key.pem"
    public_key_path = keys_dir / "public_key.pem"
    vault_key_path = keys_dir / "vault.key"

    # 2. Security
    token_authority = TokenAuthority(private_key_path, public_key_path)
    data_vault = DataVault(vault_key_path)

    # 3. Bus
    bus = MessageBus()

    # 4. Ollama
    ollama_worker = OllamaWorker()
    worker_task = asyncio.create_task(ollama_worker.run())
    ollama_proxy = OllamaProxy(ollama_worker)

    # 5. Telegram
    telegram_task = None
    telegram_token = None

    if "AEROVYU_TELEGRAM_TOKEN_ENC" in os.environ:
        try:
            raw = os.environ["AEROVYU_TELEGRAM_TOKEN_ENC"]
            encrypted = json.loads(raw)
            telegram_token = data_vault.decrypt(encrypted)
            logger.info("Telegram token loaded from encrypted env variable.")
        except Exception as exc:
            logger.error(f"Failed to decrypt Telegram token: {exc}")
    elif "AEROVYU_TELEGRAM_TOKEN" in os.environ:
        telegram_token = os.environ["AEROVYU_TELEGRAM_TOKEN"]
        logger.warning("Telegram token stored in plaintext.")

    if telegram_token:
        os.environ["AEROVYU_TELEGRAM_TOKEN"] = telegram_token
        telegram_agent = TelegramAgent(
            agent_id="agent-telegram",
            bus=bus,
            token_authority=token_authority,
            data_vault=data_vault,
        )
        telegram_task = asyncio.create_task(telegram_agent.run())
        logger.info("Telegram agent started. Bot is online.")
    else:
        logger.warning("No Telegram token configured. Skipping Telegram agent.")

    # 6. Health bot
    health_bot = HealthBotAgent(
        agent_id="agent-health",
        bus=bus,
        token_authority=token_authority,
    )
    health_task = asyncio.create_task(health_bot.run())

    logger.info("AeroVyu production services are running. Press Ctrl+C to stop.")

    # 7. Keep alive until Ctrl+C
    stop_event = asyncio.Event()
    try:
        await stop_event.wait()
    except asyncio.CancelledError:
        logger.info("Received Ctrl+C. Shutting down...")
    finally:
        for task in [telegram_task, health_task, worker_task]:
            if task is not None:
                task.cancel()
        await asyncio.gather(
            *[t for t in [telegram_task, health_task, worker_task] if t is not None],
            return_exceptions=True,
        )
        logger.info("AeroVyu stopped.")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG,   # ← shows every incoming message
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    asyncio.run(main())