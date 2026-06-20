import asyncio
import random
import time
from typing import Dict, List, Any, Union, Optional
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message


class ProxyAgent(BaseAgent):
    """ProxyAgent serves rotating User-Agents and proxies, maintaining bounded failure cooldown logs."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initializes the ProxyAgent."""
        super().__init__(agent_id, ["data.proxy"], bus, token_authority, wiki_index)
        self.user_agents = [
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_1_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Mobile/15E148 Safari/604.1",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/119.0",
        ]
        self.proxies: List[str] = [
            "http://proxy1.aerovyu.local:8080",
            "http://proxy2.aerovyu.local:8080",
        ]
        self.cooldown: Dict[str, float] = {}  # identity -> expiry timestamp
        self._clean_task: Optional[asyncio.Task] = None
        self.clean_interval = 30.0  # Runs every 30s, overrideable in tests
        self.max_cooldown_size = 500  # Bounded dictionary size to prevent leaks

    async def run(self) -> None:
        """Launches the background cooldown cleaner loop before primary message execution."""
        self._clean_task = asyncio.create_task(self._clean_cooldown())
        try:
            await super().run()
        finally:
            if self._clean_task:
                self._clean_task.cancel()

    async def _clean_cooldown(self) -> None:
        """Background loop executing memory clean sweeps on the cooldown dictionary."""
        # Wait for agent startup registration
        while not self._running:
            await asyncio.sleep(0.05)

        while True:
            try:
                await asyncio.sleep(self.clean_interval)
            except asyncio.CancelledError:
                break

            if not self._running:
                break

            now = time.time()
            # Clean expired items
            for identity, expiry in list(self.cooldown.items()):
                if now >= expiry:
                    self.cooldown.pop(identity, None)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes proxy request identity loops and reports failure cases."""
        msg_type = message.get("type") if isinstance(message, dict) else message.type
        payload = message.get("payload") if isinstance(message, dict) else message.payload

        if msg_type == "proxy.get_identity":
            now = time.time()

            # Filter User-Agents not in cooldown
            active_uas = [ua for ua in self.user_agents if self.cooldown.get(ua, 0.0) < now]
            selected_ua = random.choice(active_uas) if active_uas else self.user_agents[0]

            # Filter Proxies not in cooldown
            active_proxies = [p for p in self.proxies if self.cooldown.get(p, 0.0) < now]
            selected_proxy = random.choice(active_proxies) if active_proxies else None

            await self.send_response(
                message,
                {
                    "status": "success",
                    "user_agent": selected_ua,
                    "proxy": selected_proxy,
                },
            )

        elif msg_type == "proxy.report_failure":
            identity = payload.get("user_agent") or payload.get("proxy")
            if not identity:
                await self.send_response(message, {"status": "error", "error": "Missing 'user_agent' or 'proxy'"})
                return

            # Insert identity into cooldown for 60 seconds
            self.cooldown[identity] = time.time() + 60.0

            # Bounded memory check - evict oldest if size limit exceeded (LRU Eviction).
            # Because expiry timestamp is time.time() + 60.0, finding the minimum expiry timestamp
            # correctly identifies the entry that was added earliest (the oldest failure),
            # which will naturally expire first. This behaves as an LRU eviction for a time-based cache.
            if len(self.cooldown) > self.max_cooldown_size:
                oldest_key = min(self.cooldown, key=self.cooldown.get)
                self.cooldown.pop(oldest_key, None)

            await self.send_response(message, {"status": "success"})
        else:
            await self.send_response(
                message,
                {"status": "error", "error": f"Unsupported message type: {msg_type}"},
            )
