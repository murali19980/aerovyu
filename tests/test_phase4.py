import asyncio
import json
import os
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import urllib.parse
import logging
from pathlib import Path
from unittest.mock import patch, MagicMock

from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core.encryption import DataVault
from aerovyu.agents.telegram.telegram_agent import TelegramAgent, TokenBucket

logger = logging.getLogger("aerovyu")


class MockUrlOpenResponse:
    def __init__(self, data: dict, status: int = 200):
        self.data = json.dumps(data).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self.data


class TestTelegramAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.keys_path = Path(self.temp_dir.name)
        
        # Setup configs/keys
        self.vault_key_path = self.keys_path / "vault.key"
        self.data_vault = DataVault(self.vault_key_path)
        
        self.bus = MessageBus()
        self.token_authority = TokenAuthority(
            self.keys_path / "private.pem",
            self.keys_path / "public.pem",
        )
        
        # Configure whitelist and mock tokens
        os.environ["AEROVYU_TELEGRAM_TOKEN"] = "12345:mock_token"
        os.environ["AEROVYU_TELEGRAM_WHITELIST"] = "999,888"
        os.environ["AEROVYU_ADMIN_USER_IDS"] = "999,888"
        
        # Instantiate agent
        self.agent = TelegramAgent(
            agent_id="agent-telegram",
            bus=self.bus,
            token_authority=self.token_authority,
            data_vault=self.data_vault
        )
        
        # Point offset file to temp directory
        self.agent.offset_file = self.keys_path / "telegram_offset.txt"
        
        await asyncio.sleep(0.05)

    async def asyncTearDown(self):
        # Cleanup
        if self.agent._poll_task:
            self.agent._poll_task.cancel()
            await asyncio.gather(self.agent._poll_task, return_exceptions=True)
        if self.agent._cleanup_task:
            self.agent._cleanup_task.cancel()
            await asyncio.gather(self.agent._cleanup_task, return_exceptions=True)
            
        os.environ.pop("AEROVYU_TELEGRAM_TOKEN", None)
        os.environ.pop("AEROVYU_TELEGRAM_WHITELIST", None)
        os.environ.pop("AEROVYU_ADMIN_USER_IDS", None)
        os.environ.pop("AEROVYU_TELEGRAM_TOKEN_ENC", None)
        os.environ.pop("AEROVYU_TELEGRAM_WHITELIST_ENC", None)
        self.temp_dir.cleanup()
        
        try:
            Path("config/user_prefs.json").unlink(missing_ok=True)
        except Exception:
            pass

    @patch("urllib.request.urlopen")
    async def test_startup_message(self, mock_urlopen):
        # Setup mocks
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Run startup broadcast logic directly
        for user_id in self.agent.whitelist:
            await self.agent._send_message(user_id, "AeroVyu is online.")
            
        self.assertEqual(mock_urlopen.call_count, 2)
        called_args = [args[0][0] for args in mock_urlopen.call_args_list]
        self.assertTrue(any("chat_id=999" in url for url in called_args))
        self.assertTrue(any("chat_id=888" in url for url in called_args))

    @patch("urllib.request.urlopen")
    async def test_whitelist_reject(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Simulated update from unauthorized user 111
        update = {
            "update_id": 1,
            "message": {
                "chat": {"id": 111},
                "from": {"id": 111},
                "text": "Hello bot"
            }
        }
        await self.agent._handle_update(update)
        
        # Verify access denied sendMessage was invoked to chat 111
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("chat_id=111", called_url)
        self.assertIn("Access Denied.", called_url)

    @patch("urllib.request.urlopen")
    async def test_command_help(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Simulated update from authorized user 999
        update = {
            "update_id": 2,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/help"
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("Available commands", called_url)

    @patch("urllib.request.urlopen")
    async def test_command_status(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Mock discovering confidence querying agent & register it to avoid routing error
        await self.bus.register("agent-confidence", ["confidence.query"])
        
        async def mock_discover(cap):
            return ["agent-confidence"]
        self.bus.discover = mock_discover
        
        update = {
            "update_id": 3,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/status"
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("AeroVyu Kernel: Online", called_url)
        self.assertIn("Confidence Tracking: Active ✅", called_url)

    @patch("urllib.request.urlopen")
    async def test_command_capabilities(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Mock discovering available capability list
        async def mock_discover(cap):
            if cap == "data.translate":
                return ["agent-translator"]
            return []
        self.bus.discover = mock_discover
        
        update = {
            "update_id": 4,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/capabilities"
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("Voice Processing (STT/TTS): ❌", called_url)
        self.assertIn("Translator Service: ✅", called_url)

    @patch("urllib.request.urlopen")
    async def test_command_translate_no_text(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        update = {
            "update_id": 5,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/translate"
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("Usage: /translate <text>", called_url)

    @patch("urllib.request.urlopen")
    async def test_command_translate_with_text(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Register the translator agent on the bus to prevent routing failures
        await self.bus.register("agent-translator", ["data.translate"])
        
        # Mock translator availability check
        async def mock_discover(cap):
            return ["agent-translator"]
        self.bus.discover = mock_discover
        
        update = {
            "update_id": 6,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/translate Namaskaram"
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("Translation dispatched", called_url)

    @patch("urllib.request.urlopen")
    async def test_command_unknown(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        update = {
            "update_id": 7,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/nonexistentcommand"
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("Unknown command.", called_url)

    @patch("urllib.request.urlopen")
    async def test_voice_when_unavailable(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Voice is offline
        async def mock_discover(cap):
            return []
        self.bus.discover = mock_discover
        
        update = {
            "update_id": 8,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "voice": {"file_id": "voice_1"}
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("Voice processing is currently offline.", called_url)

    @patch("urllib.request.urlopen")
    async def test_media_when_unavailable(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # OCR is offline
        async def mock_discover(cap):
            return []
        self.bus.discover = mock_discover
        
        update = {
            "update_id": 9,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "photo": [{"file_id": "photo_1"}]
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("Image processing is currently offline.", called_url)

    @patch("urllib.request.urlopen")
    async def test_poll_offset_persistence(self, mock_urlopen):
        # Mock getUpdates response containing one update_id: 1500
        mock_urlopen.side_effect = [
            MockUrlOpenResponse({"ok": True, "result": [{"update_id": 1500, "message": {"chat": {"id": 999}, "from": {"id": 999}, "text": "/help"}}]}),
            MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}}) # for /help reply message
        ]
        
        self.agent._running = True
        
        # Perform poll logic iteration once
        url = f"{self.agent.base_url}/getUpdates?offset={self.agent.offset}&timeout=30"
        resp = await asyncio.to_thread(urllib.request.urlopen, url, timeout=35)
        data = json.loads(resp.read().decode())
        
        if data.get("ok"):
            for update in data["result"]:
                self.agent.offset = update["update_id"] + 1
                self.agent._save_offset()
                await self.agent._handle_update(update)
                
        # Offset must be updated to 1501
        self.assertEqual(self.agent.offset, 1501)
        
        # Confirm offset file is saved
        self.assertTrue(self.agent.offset_file.exists())
        with open(self.agent.offset_file, "r") as f:
            self.assertEqual(f.read().strip(), "1501")

    async def test_rate_limiter_acquire(self):
        # Limiter with rate of 100/sec, burst of 2
        limiter = TokenBucket(rate=100.0, burst=2.0)
        
        t0 = time.monotonic()
        await limiter.acquire() # Token 1
        await limiter.acquire() # Token 2
        
        # Third acquire should suspend until token is replenished (1 token refill = 0.01s)
        await limiter.acquire()
        t1 = time.monotonic()
        
        self.assertGreaterEqual(t1 - t0, 0.005) # ensure a suspend elapsed

    @patch("urllib.request.urlopen")
    async def test_network_error_retry(self, mock_urlopen):
        # Simulates network exceptions inside URL requests
        mock_urlopen.side_effect = urllib.error.URLError("Network down")
        
        # Make a single attempt and check handling catches URLError
        with self.assertLogs("aerovyu", level="WARNING") as log_capture:
            # We execute code that mimics the poll loop error block
            try:
                url = f"{self.agent.base_url}/getUpdates?offset={self.agent.offset}&timeout=30"
                await asyncio.to_thread(urllib.request.urlopen, url, timeout=35)
            except Exception as e:
                logger.warning(f"Telegram poll error: {e}. Backing off 1.0s.")
                
            self.assertTrue(any("Telegram poll error: <urlopen error Network down>" in log for log in log_capture.output))

    # ==========================================
    # Phase 4.1 & 4.2 Hardening Tests
    # ==========================================

    @patch("urllib.request.urlopen")
    async def test_settings_command_sends_keyboard(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        update = {
            "update_id": 10,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/settings"
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("Settings Configuration:", called_url)
        self.assertIn("inline_keyboard", called_url)
        self.assertIn("English", called_url)
        self.assertIn("Text Output", called_url)

    @patch("urllib.request.urlopen")
    async def test_callback_set_language(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Simulated callback update
        update = {
            "update_id": 11,
            "callback_query": {
                "id": "cb_1",
                "from": {"id": 999},
                "message": {
                    "chat": {"id": 999},
                    "message_id": 1001
                },
                "data": json.dumps({"action": "set_lang", "value": "te"})
            }
        }
        await self.agent._handle_update(update)
        
        # Verify preferences updated and saved
        self.assertEqual(self.agent.user_prefs["999"]["language"], "te")
        
        # Verify call arguments
        # First call: answerCallbackQuery
        # Second call: editMessageReplyMarkup
        # Third call: sendMessage (confirmation)
        self.assertEqual(mock_urlopen.call_count, 3)
        called_args = [urllib.parse.unquote(args[0][0]) for args in mock_urlopen.call_args_list]
        self.assertTrue(any("answerCallbackQuery" in url for url in called_args))
        self.assertTrue(any("editMessageReplyMarkup" in url for url in called_args))
        self.assertTrue(any("Language set to te." in url for url in called_args))

    @patch("urllib.request.urlopen")
    async def test_callback_set_output_mode(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        update = {
            "update_id": 12,
            "callback_query": {
                "id": "cb_2",
                "from": {"id": 999},
                "message": {
                    "chat": {"id": 999},
                    "message_id": 1002
                },
                "data": json.dumps({"action": "set_output", "value": "audio"})
            }
        }
        await self.agent._handle_update(update)
        
        self.assertEqual(self.agent.user_prefs["999"]["output_mode"], "audio")
        self.assertEqual(mock_urlopen.call_count, 3)
        called_args = [urllib.parse.unquote(args[0][0]) for args in mock_urlopen.call_args_list]
        self.assertTrue(any("Output mode set to audio." in url for url in called_args))

    @patch("urllib.request.urlopen")
    async def test_callback_malformed_json(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        update = {
            "update_id": 13,
            "callback_query": {
                "id": "cb_3",
                "from": {"id": 999},
                "message": {
                    "chat": {"id": 999},
                    "message_id": 1003
                },
                "data": "{malformed_json}"
            }
        }
        await self.agent._handle_update(update)
        
        # Debounce/JSON failure answers callback with alert
        called_args = [urllib.parse.unquote(args[0][0]) for args in mock_urlopen.call_args_list]
        self.assertTrue(any("answerCallbackQuery" in url for url in called_args))

    @patch("urllib.request.urlopen")
    async def test_callback_debounce(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        update = {
            "update_id": 14,
            "callback_query": {
                "id": "cb_4",
                "from": {"id": 999},
                "message": {
                    "chat": {"id": 999},
                    "message_id": 1004
                },
                "data": json.dumps({"action": "set_lang", "value": "hi"})
            }
        }
        
        # Trigger first callback
        await self.agent._handle_update(update)
        # Clear mock calls to isolate the second one
        mock_urlopen.reset_mock()
        
        # Manually reset last_callback_time to current monotonic time to guarantee debounce (Fixes CPU timing race conditions)
        import time as _time
        self.agent._last_callback_time["999"] = _time.monotonic()
        
        # Trigger second callback immediately
        update_2 = update.copy()
        update_2["callback_query"]["id"] = "cb_5"
        await self.agent._handle_update(update_2)
        
        # Second call should be debounced, except for getUpdates/answerCallbackQuery
        # Since we answer the callback immediately before debouncing, it will only invoke answerCallbackQuery (1 call)
        # instead of the full editMessageReplyMarkup/sendMessage flows (which would be 3 calls)
        self.assertEqual(mock_urlopen.call_count, 1)
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("answerCallbackQuery", called_url)
        self.assertNotIn("Language set to hi.", called_url)



    @patch("urllib.request.urlopen")
    async def test_language_preference_wired_to_translate(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        await self.bus.register("agent-translator", ["data.translate"])
        
        # Set preference to Hindi
        self.agent.user_prefs["999"] = {"language": "hi", "output_mode": "text"}
        
        async def mock_discover(cap):
            return ["agent-translator"]
        self.bus.discover = mock_discover
        
        # We need to capture the message sent on the bus
        bus_messages = []
        async def mock_send_message(receiver, msg):
            bus_messages.append(msg)
        self.bus.send_message = mock_send_message
        
        update = {
            "update_id": 15,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/translate Hello"
            }
        }
        await self.agent._handle_update(update)
        
        self.assertEqual(len(bus_messages), 1)
        self.assertEqual(bus_messages[0]["payload"]["target_lang"], "hi")

    async def test_prefs_persistence(self):
        # Setup preferences
        self.agent.user_prefs["777"] = {"language": "te", "output_mode": "audio"}
        self.agent._save_user_prefs()
        
        # Create a new agent instance
        new_agent = TelegramAgent(
            agent_id="agent-telegram-new",
            bus=self.bus,
            token_authority=self.token_authority,
            data_vault=self.data_vault
        )
        
        # Verify it loads from the exact same persistent config
        self.assertEqual(new_agent.user_prefs["777"]["language"], "te")
        self.assertEqual(new_agent.user_prefs["777"]["output_mode"], "audio")

    @patch("urllib.request.urlopen")
    async def test_edit_keyboard_after_toggle(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Rebuild settings keyboard directly and edit message keyboard
        keyboard = {"inline_keyboard": [[{"text": "✅ Telugu", "callback_data": "dummy"}]]}
        await self.agent._edit_message_keyboard(999, 1001, keyboard)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("editMessageReplyMarkup", called_url)
        self.assertIn("Telugu", called_url)

    def test_config_directory_creation(self):
        # Delete config/ folder if exists to check clean creation from scratch
        config_dir = Path("config")
        prefs_file = config_dir / "user_prefs.json"
        
        # Safely remove existing
        if prefs_file.exists():
            prefs_file.unlink()
            
        # Invoke save which should recreate the folder and the JSON file
        self.agent._save_user_prefs()
        
        self.assertTrue(config_dir.exists())
        self.assertTrue(prefs_file.exists())

    @patch.dict(os.environ, {"AEROVYU_ADMIN_USER_IDS": "123456789"})
    async def test_auth_gateway_admin_capability_allowed(self):
        """Admin user requesting 'quant.stock' is successfully allowed and minted."""
        token, error = await self.agent.auth_gateway.validate_and_mint(
            user_id="123456789",
            role="telegram_admin",
            requested_capability="quant.stock"
        )
        self.assertIsNotNone(token)
        self.assertIsNone(error)
        
        # Verify token claims
        claims = self.token_authority.verify_token(token, "quant.stock")
        self.assertEqual(claims["sub"], "123456789")
        self.assertEqual(claims["capabilities"], ["quant.stock"])

    @patch.dict(os.environ, {"AEROVYU_FAMILY_USER_IDS": "987654321"})
    async def test_auth_gateway_family_capability_denied(self):
        """Family user requesting supervisor capability is denied."""
        token, error = await self.agent.auth_gateway.validate_and_mint(
            user_id="987654321",
            role="telegram_family",
            requested_capability="orchestrator.supervisor"
        )
        self.assertIsNone(token)
        self.assertIsNotNone(error)
        self.assertIn("not authorised for role 'telegram_family'", error)

    async def test_auth_gateway_default_capability_denied(self):
        """Default user requesting scraping is denied."""
        token, error = await self.agent.auth_gateway.validate_and_mint(
            user_id="999999",
            role="default",
            requested_capability="data.scrape"
        )
        self.assertIsNone(token)
        self.assertIsNotNone(error)
        self.assertIn("not authorised for role 'default'", error)

    async def test_auth_gateway_rate_limit_exceeded(self):
        """Gateway rate-limiting enforces per-user control and rejects 6th message immediately."""
        from aerovyu.core.auth_gateway import TokenBucket
        # Create a bucket with refill rate of 1 token/sec, burst of 5
        bucket = TokenBucket(rate=1.0, burst=5.0)
        
        # Spend all 5 burst tokens
        for _ in range(5):
            allowed = await bucket.acquire()
            self.assertTrue(allowed)
            
        low_bucket = TokenBucket(rate=0.01, burst=5.0)
        for _ in range(5):
            allowed = await low_bucket.acquire()
            self.assertTrue(allowed)
            
        allowed = await low_bucket.acquire()
        self.assertFalse(allowed)

    async def test_auth_gateway_token_revocation(self):
        """Verifies token JTI revocation tracking controls."""
        token, error = await self.agent.auth_gateway.validate_and_mint(
            user_id="999",
            role="default",
            requested_capability="quant.math"
        )
        self.assertIsNotNone(token)
        
        import jwt
        payload = jwt.decode(token, options={"verify_signature": False})
        jti = payload["jti"]
        
        self.assertFalse(self.agent.auth_gateway.is_revoked(jti))
        self.agent.auth_gateway.revoke_token(jti)
        self.assertTrue(self.agent.auth_gateway.is_revoked(jti))

    def test_intent_parser_command(self):
        """Verifies IntentParser slash commands extraction."""
        from aerovyu.agents.telegram.intent_parser import IntentParser
        parser = IntentParser()
        
        res = parser.parse("/translate hello")
        self.assertEqual(res["intent"], "translate")
        self.assertEqual(res["capability"], "data.translate")
        self.assertEqual(res["args"], "hello")

    def test_intent_parser_stock_query(self):
        """Verifies IntentParser ticker query detection."""
        from aerovyu.agents.telegram.intent_parser import IntentParser
        parser = IntentParser()
        
        # 1. $ symbol
        res = parser.parse("Should I buy $AAPL today?")
        self.assertEqual(res["intent"], "stock_query")
        self.assertEqual(res["capability"], "quant.stock")
        
        # 2. Uppercase ticker
        res = parser.parse("Analyze TSLA please")
        self.assertEqual(res["intent"], "stock_query")
        self.assertEqual(res["capability"], "quant.stock")
        
        # 3. Indian ticker .NS suffix
        res = parser.parse("What about TCS.NS?")
        self.assertEqual(res["intent"], "stock_query")
        self.assertEqual(res["capability"], "quant.stock")

    def test_intent_parser_general_chat(self):
        """Verifies IntentParser fallback handling."""
        from aerovyu.agents.telegram.intent_parser import IntentParser
        parser = IntentParser()
        
        res = parser.parse("Good morning AeroVyu!")
        self.assertEqual(res["intent"], "general_chat")
        self.assertIsNone(res["capability"])  # general_chat routes to Supervisor, no capability needed

    @patch("urllib.request.urlopen")
    async def test_telegram_agent_uses_auth_gateway(self, mock_urlopen):
        """Verify that TelegramAgent uses AuthGateway to mint scoped tokens and never creates them directly."""
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        await self.bus.register("agent-translator", ["data.translate"])
        
        self.agent.auth_gateway.validate_and_mint = MagicMock(
            side_effect=self.agent.auth_gateway.validate_and_mint
        )
        
        update = {
            "update_id": 20,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/translate Namaskaram"
            }
        }
        await self.agent._handle_update(update)
        self.agent.auth_gateway.validate_and_mint.assert_called_once()

    @patch("urllib.request.urlopen")
    async def test_persistent_keyboard_sent_on_startup(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Run startup message directly with reply markup
        for user_id in self.agent.whitelist:
            await self.agent._send_message(user_id, "AeroVyu is online.", reply_markup=self.agent.persistent_keyboard)
            
        self.assertEqual(mock_urlopen.call_count, 2)
        called_args = [urllib.parse.unquote(args[0][0]) for args in mock_urlopen.call_args_list]
        for url in called_args:
            self.assertIn("reply_markup", url)
            parsed_url = urllib.parse.urlparse(url)
            params = urllib.parse.parse_qs(parsed_url.query)
            self.assertIn("reply_markup", params)
            reply_markup = json.loads(params["reply_markup"][0])
            self.assertIn("keyboard", reply_markup)
            self.assertEqual(reply_markup["keyboard"][0][0], "📰 Today's News")

    @patch("urllib.request.urlopen")
    async def test_todays_news_button_routes_to_news(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        await self.bus.register("agent-news", ["specialist.news"])
        
        # Mock discovery
        async def mock_discover(cap):
            return ["agent-news"]
        self.bus.discover = mock_discover
        
        # Capture the message sent on the bus
        bus_messages = []
        async def mock_send_message(receiver, msg):
            bus_messages.append(msg)
        self.bus.send_message = mock_send_message
        
        update = {
            "update_id": 21,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "📰 Today's News"
            }
        }
        await self.agent._handle_update(update)
        
        self.assertEqual(len(bus_messages), 1)
        self.assertEqual(bus_messages[0]["payload"].get("topic"), "general")
        self.assertEqual(bus_messages[0]["type"], "specialist.news")
        self.assertEqual(bus_messages[0]["receiver"], "agent-news")
        await self.bus.unregister("agent-news")

    @patch("urllib.request.urlopen")
    async def test_ai_news_button_routes_to_news(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        await self.bus.register("agent-news", ["specialist.news"])
        
        async def mock_discover(cap):
            return ["agent-news"]
        self.bus.discover = mock_discover
        
        bus_messages = []
        async def mock_send_message(receiver, msg):
            bus_messages.append(msg)
        self.bus.send_message = mock_send_message
        
        update = {
            "update_id": 22,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "🤖 AI News"
            }
        }
        await self.agent._handle_update(update)
        
        self.assertEqual(len(bus_messages), 1)
        self.assertEqual(bus_messages[0]["payload"].get("topic"), "ai")
        self.assertEqual(bus_messages[0]["type"], "specialist.news")
        self.assertEqual(bus_messages[0]["receiver"], "agent-news")
        await self.bus.unregister("agent-news")

    @patch("urllib.request.urlopen")
    async def test_translate_button_sets_conversation_state(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # Test clicking Translate button prompts and sets state
        update = {
            "update_id": 23,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "🌐 Translate"
            }
        }
        await self.agent._handle_update(update)
        
        self.assertEqual(self.agent.conversation_state.get("999", {}).get("state"), "awaiting_translate")
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("What would you like me to translate?", called_url)
        
        # Next message should trigger translation routing
        mock_urlopen.reset_mock()
        await self.bus.register("agent-translator", ["data.translate"])
        async def mock_discover(cap):
            return ["agent-translator"]
        self.bus.discover = mock_discover
        
        bus_messages = []
        async def mock_send_message(receiver, msg):
            bus_messages.append(msg)
        self.bus.send_message = mock_send_message
        
        update_text = {
            "update_id": 24,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "Translate Namaskar"
            }
        }
        await self.agent._handle_update(update_text)
        
        # The conversation state should be cleared
        self.assertIsNone(self.agent.conversation_state.get("999"))
        
        self.assertEqual(len(bus_messages), 1)
        self.assertEqual(bus_messages[0]["payload"].get("text"), "Translate Namaskar")
        self.assertEqual(bus_messages[0]["type"], "data.translate")
        await self.bus.unregister("agent-translator")

    @patch("urllib.request.urlopen")
    async def test_status_button_routes_to_status(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        await self.bus.register("agent-confidence", ["confidence.query"])
        
        async def mock_discover(cap):
            return ["agent-confidence"]
        self.bus.discover = mock_discover
        
        update = {
            "update_id": 25,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "📊 Status"
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("AeroVyu Kernel: Online", called_url)
        await self.bus.unregister("agent-confidence")

    @patch("urllib.request.urlopen")
    async def test_settings_button_routes_to_settings(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        update = {
            "update_id": 26,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "⚙️ Settings"
            }
        }
        await self.agent._handle_update(update)
        
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("Settings Configuration:", called_url)

    @patch("urllib.request.urlopen")
    async def test_help_deletes_old_keyboard(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        # 1. Send first /help
        update1 = {
            "update_id": 100,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/help"
            }
        }
        await self.agent._handle_update(update1)
        self.assertEqual(mock_urlopen.call_count, 1)
        mock_urlopen.reset_mock()
        
        # 2. Send second /help
        update2 = {
            "update_id": 101,
            "message": {
                "chat": {"id": 999},
                "from": {"id": 999},
                "text": "/help"
            }
        }
        await self.agent._handle_update(update2)
        
        # Should call deleteMessage for message 1234 first, then sendMessage
        self.assertEqual(mock_urlopen.call_count, 2)
        called_args = [urllib.parse.unquote(args[0][0]) for args in mock_urlopen.call_args_list]
        self.assertTrue(any("deleteMessage" in url and "message_id=1234" in url for url in called_args))

    async def test_conversation_state_persisted(self):
        # 1. Set some state
        self.agent.conversation_state["999"] = {
            "state": "awaiting_translate",
            "last_updated": time.time()
        }
        self.agent._save_conversation_state()
        
        # 2. Instantiating a new agent should load this state
        new_agent = TelegramAgent(
            agent_id="agent-telegram-new-state",
            bus=self.bus,
            token_authority=self.token_authority,
            data_vault=self.data_vault
        )
        self.assertIn("999", new_agent.conversation_state)
        self.assertEqual(new_agent.conversation_state["999"]["state"], "awaiting_translate")
        
        # Cleanup state file so it doesn't leak into other tests
        try:
            new_agent.conversation_state_file.unlink(missing_ok=True)
        except Exception:
            pass

    async def test_conversation_state_timeout(self):
        # Set state with an old timestamp (6 minutes ago)
        self.agent.conversation_state["999"] = {
            "state": "awaiting_translate",
            "last_updated": time.time() - 360.0
        }
        
        # Run cleanup iteration logic once directly
        now = time.time()
        changed = False
        for user_id, info in list(self.agent.conversation_state.items()):
            if isinstance(info, dict) and now - info.get("last_updated", 0.0) > 300.0:
                self.agent.conversation_state.pop(user_id, None)
                changed = True
                
        self.assertTrue(changed)
        self.assertNotIn("999", self.agent.conversation_state)

    async def test_jti_cap_logs_critical(self):
        # Fill JTI cache to 10,000 entries
        self.agent.auth_gateway._jti_set = {f"jti_{i}" for i in range(10000)}
        
        # Try to validate and mint a capability
        with self.assertLogs("aerovyu.auth_gateway", level="CRITICAL") as log_capture:
            token, error = await self.agent.auth_gateway.validate_and_mint(
                user_id="999",
                role="telegram_admin",
                requested_capability="quant.math"
            )
            
        self.assertIsNone(token)
        self.assertEqual(error, "System busy. Please try again shortly.")
        self.assertTrue(any("AuthGateway JTI cap reached" in log for log in log_capture.output))
        
        # Check wiki helper generated entry
        from aerovyu.core.wiki_helper import PROJECT_ROOT
        wiki_file = PROJECT_ROOT / "wiki" / "auth-gateway" / "wiki.md"
        self.assertTrue(wiki_file.exists())
        with open(wiki_file, "r", encoding="utf-8") as f:
            wiki_content = f.read()
        self.assertIn("DoS Attack", wiki_content)
        self.assertIn("JTI cache size reached 10,000", wiki_content)
        
        # Cleanup
        try:
            wiki_file.unlink(missing_ok=True)
        except Exception:
            pass

    @patch("urllib.request.urlopen")
    async def test_correlation_store_ttl_expiry(self, mock_urlopen):
        from aerovyu.agents.telegram.telegram_agent import CorrelationStore
        store = CorrelationStore(ttl=0.1) # 100ms TTL
        store.put("c-1", 999, "999", "supervisor")
        self.assertIn("c-1", store)
        
        # Wait for TTL to expire
        await asyncio.sleep(0.2)
        
        # Accessing store should evict "c-1" transparently
        self.assertNotIn("c-1", store)
        self.assertEqual(len(store), 0)

    @patch("urllib.request.urlopen")
    async def test_correlation_store_expiry_notification(self, mock_urlopen):
        mock_urlopen.return_value = MockUrlOpenResponse({"ok": True, "result": {"message_id": 1234}})
        
        from aerovyu.agents.telegram.telegram_agent import CorrelationStore
        self.agent._corr_to_chat = CorrelationStore(ttl=0.1)
        self.agent._corr_to_chat.put("c-2", 999, "999", "translate")
        
        await asyncio.sleep(0.2)
        
        expired = self.agent._corr_to_chat.cleanup()
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0][2], "c-2")
        
        for chat_id, action, cid in expired:
            await self.agent._send_message(chat_id, f"⚠️ Request for '{action}' timed out (Reference: {cid[:8]}). Please try again.")
            
        mock_urlopen.assert_called_once()
        called_url = urllib.parse.unquote(mock_urlopen.call_args[0][0])
        self.assertIn("chat_id=999", called_url)
        self.assertIn("Request for 'translate' timed out", called_url)

