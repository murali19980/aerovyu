import asyncio
import datetime
import tempfile
import unittest
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from aerovyu.agents.specialist.reminder_agent import ReminderAgent
from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority
from aerovyu.core.schema import Message


class TestReminderAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        temp_path = Path(self.temp_dir.name)
        self.private_key_path = temp_path / "private.pem"
        self.public_key_path = temp_path / "public.pem"
        self.authority = TokenAuthority(self.private_key_path, self.public_key_path)
        self.bus = MessageBus()
        
        # Instantiate ReminderAgent
        self.agent = ReminderAgent("agent-reminder", self.bus, self.authority)
        # Use temp DB path for test isolation
        self.agent.db_path = str(temp_path / "reminders.db")
        self.agent._init_db()

    async def asyncTearDown(self):
        self.agent._running = False
        self.temp_dir.cleanup()

    def test_parse_natural_time_relative(self):
        # 1. Test "in 30 minutes"
        now = datetime.datetime.now(datetime.timezone.utc)
        parsed = self.agent._parse_natural_time("remind me to call Mom in 30 minutes")
        self.assertIsNotNone(parsed)
        diff = parsed - now
        self.assertAlmostEqual(diff.total_seconds(), 30 * 60, delta=10)

        # 2. Test "in 2 hours"
        parsed = self.agent._parse_natural_time("remind me to run tests in 2 hours")
        self.assertIsNotNone(parsed)
        diff = parsed - now
        self.assertAlmostEqual(diff.total_seconds(), 2 * 3600, delta=10)

    def test_parse_natural_time_absolute(self):
        # Test "at 8 PM"
        parsed = self.agent._parse_natural_time("remind me to call Mom at 8 PM")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.tzinfo, datetime.timezone.utc)
        
        # Test "tomorrow at 9 AM"
        parsed = self.agent._parse_natural_time("tomorrow at 9 AM call Mom")
        self.assertIsNotNone(parsed)

    async def test_set_and_list_reminders(self):
        token = self.authority.create_token("user-123", ["specialist.reminder"], lifespan=60)
        
        # Send action "set"
        set_msg = {
            "sender": "test-user",
            "receiver": "agent-reminder",
            "correlation_id": "corr-set",
            "token": token,
            "type": "specialist.reminder",
            "payload": {
                "action": "set",
                "text": "remind me to cook dinner in 45 minutes",
                "user_id": "user-123",
                "chat_id": "chat-999"
            }
        }
        
        # Capture response
        responses = []
        async def mock_send_message(receiver, msg):
            responses.append(msg)
        self.bus.send_message = mock_send_message
        
        await self.agent.process(set_msg)
        
        self.assertEqual(len(responses), 1)
        resp_payload = responses[0]["payload"]
        self.assertEqual(resp_payload["status"], "set")
        self.assertEqual(resp_payload["message"], "cook dinner")
        self.assertIsNotNone(resp_payload["reminder_id"])
        
        # Now call list action
        list_msg = {
            "sender": "test-user",
            "receiver": "agent-reminder",
            "correlation_id": "corr-list",
            "token": token,
            "type": "specialist.reminder",
            "payload": {
                "action": "list",
                "user_id": "user-123"
            }
        }
        responses.clear()
        await self.agent.process(list_msg)
        self.assertEqual(len(responses), 1)
        list_payload = responses[0]["payload"]
        self.assertEqual(list_payload["status"], "success")
        self.assertEqual(len(list_payload["reminders"]), 1)
        self.assertEqual(list_payload["reminders"][0]["message"], "cook dinner")


if __name__ == "__main__":
    unittest.main()
