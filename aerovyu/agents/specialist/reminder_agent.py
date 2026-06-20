import os
import re
import time
import sqlite3
import logging
import asyncio
import datetime
from typing import Dict, List, Any, Optional, Union

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message
from aerovyu.core.wiki_helper import append_wiki_entry

logger = logging.getLogger("aerovyu.agents.specialist.reminder")


class ReminderAgent(BaseAgent):
    """ReminderAgent parses natural-language inputs to set, list, delete, or snooze reminders using an SQLite database."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> None:
        super().__init__(agent_id, ["specialist.reminder"], bus, token_authority, wiki_index)
        self.db_path = "data/reminders.db"
        os.makedirs("data", exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        """Initialises the SQLite reminders database table."""
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT,
                    chat_id TEXT,
                    message TEXT,
                    trigger_time_utc TEXT,
                    created_at TEXT,
                    fired INTEGER DEFAULT 0,
                    recurrence TEXT
                )
            """)
            conn.commit()
        finally:
            conn.close()

    def _parse_natural_time(self, text: str) -> Optional[datetime.datetime]:
        """Extracts UTC trigger time from natural-language text.
        Supports:
        - "in N minutes"
        - "at HH:MM AM/PM" / "at HH PM"
        - "tomorrow at HH AM/PM"
        - "on WEEKDAY at HH AM/PM"
        """
        text_lower = text.lower().strip()
        now = datetime.datetime.now(datetime.timezone.utc)

        # 1. Relative: "in N minutes"
        m = re.search(r"\bin\s+(\d+)\s+minutes?\b", text_lower)
        if m:
            minutes = int(m.group(1))
            return now + datetime.timedelta(minutes=minutes)

        # 2. Relative: "in N hours"
        m = re.search(r"\bin\s+(\d+)\s+hours?\b", text_lower)
        if m:
            hours = int(m.group(1))
            return now + datetime.timedelta(hours=hours)

        # Determine target base date locally
        local_now = datetime.datetime.now()
        local_target_date = local_now.date()

        if "tomorrow" in text_lower:
            local_target_date += datetime.timedelta(days=1)
        else:
            # Check for weekday: "on friday" or similar
            weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
            for idx, day in enumerate(weekdays):
                if f"on {day}" in text_lower or day in text_lower:
                    current_weekday = local_now.weekday()
                    target_weekday = idx
                    days_ahead = target_weekday - current_weekday
                    if days_ahead <= 0:
                        days_ahead += 7
                    local_target_date = local_now.date() + datetime.timedelta(days=days_ahead)
                    break

        # Time extraction: "at 8 pm", "at 9:30 am", "at 15:30"
        m = re.search(r"\bat\s+(\d+)(?::(\d+))?\s*(am|pm)?\b", text_lower)
        if m:
            hour = int(m.group(1))
            minute = int(m.group(2)) if m.group(2) else 0
            ampm = m.group(3)

            if ampm == "pm" and hour < 12:
                hour += 12
            elif ampm == "am" and hour == 12:
                hour = 0

            try:
                local_dt = datetime.datetime.combine(local_target_date, datetime.time(hour, minute))
                # If target local time is in the past, push it to tomorrow
                if local_dt < local_now and "tomorrow" not in text_lower and not any(d in text_lower for d in weekdays):
                    local_dt += datetime.timedelta(days=1)

                local_tz = datetime.datetime.now().astimezone().tzinfo
                local_dt_tz = local_dt.replace(tzinfo=local_tz)
                return local_dt_tz.astimezone(datetime.timezone.utc)
            except Exception:
                pass

        return None

    async def run(self) -> None:
        """Starts the agent background reminder poll loop."""
        self._running = True
        asyncio.create_task(self._reminder_check_loop(), name="reminder-check-loop")
        await super().run()

    async def _reminder_check_loop(self) -> None:
        """Polls for due reminders and dispatches them to telegram_agent."""
        while self._running:
            try:
                await asyncio.sleep(15)  # Quick check every 15s to be responsive
                now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

                conn = sqlite3.connect(self.db_path)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "SELECT * FROM reminders WHERE trigger_time_utc <= ? AND fired = 0",
                        (now_str,)
                    )
                    due = cursor.fetchall()
                finally:
                    conn.close()

                for r in due:
                    chat_id = r["chat_id"]
                    msg_text = r["message"]
                    r_id = r["id"]
                    recurrence = r["recurrence"]
                    trigger_time_str = r["trigger_time_utc"]

                    targets = await self.bus.discover("interface.telegram")
                    if targets:
                        target = targets[0]
                        token = self.token_authority.create_token(
                            self.agent_id, ["interface.telegram"], lifespan=60
                        )
                        # Medication reminders (💊) already have their own prefix
                        if msg_text.startswith("💊"):
                            notify_text = msg_text
                        else:
                            notify_text = f"⏰ **Reminder**: {msg_text}"
                        notify_payload = {
                            "text": notify_text
                        }
                        if chat_id:
                            notify_payload["chat_id"] = chat_id

                        await self.bus.send_message(target, {
                            "sender": self.agent_id,
                            "receiver": target,
                            "correlation_id": f"remind-fire-{r_id}-{int(time.time())}",
                            "token": token,
                            "type": "telegram.notify",
                            "payload": notify_payload
                        })

                    # Mark as fired and schedule next if recurring
                    conn = sqlite3.connect(self.db_path)
                    cursor = conn.cursor()
                    try:
                        cursor.execute("UPDATE reminders SET fired = 1 WHERE id = ?", (r_id,))
                        if recurrence == "daily":
                            next_time = datetime.datetime.strptime(trigger_time_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc) + datetime.timedelta(days=1)
                            next_time_str = next_time.strftime("%Y-%m-%dT%H:%M:%SZ")
                            cursor.execute(
                                "INSERT INTO reminders (user_id, chat_id, message, trigger_time_utc, created_at, fired, recurrence) VALUES (?, ?, ?, ?, ?, 0, ?)",
                                (r["user_id"], r["chat_id"], msg_text, next_time_str, now_str, recurrence)
                            )
                        elif recurrence == "weekly":
                            next_time = datetime.datetime.strptime(trigger_time_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc) + datetime.timedelta(weeks=1)
                            next_time_str = next_time.strftime("%Y-%m-%dT%H:%M:%SZ")
                            cursor.execute(
                                "INSERT INTO reminders (user_id, chat_id, message, trigger_time_utc, created_at, fired, recurrence) VALUES (?, ?, ?, ?, ?, 0, ?)",
                                (r["user_id"], r["chat_id"], msg_text, next_time_str, now_str, recurrence)
                            )
                        conn.commit()
                    finally:
                        conn.close()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in reminder poll check loop: {e}")

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        if not payload:
            await self.send_response(message, {"status": "error", "error": "Missing payload."})
            return

        action = payload.get("action")
        user_id = payload.get("user_id")
        chat_id = payload.get("chat_id")

        try:
            if action == "set":
                text = payload.get("text")
                if not text:
                    await self.send_response(message, {"status": "error", "error": "Missing text for reminder."})
                    return

                trigger_time = self._parse_natural_time(text)
                if not trigger_time:
                    await self.send_response(message, {"status": "error", "error": "Could not parse trigger time."})
                    return

                # Clean up reminder content
                msg_text = text
                msg_text = re.sub(r"(?i)^remind\s+(?:me\s+)?(?:to\s+)?", "", msg_text).strip()
                msg_text = re.sub(r"(?i)\bin\s+\d+\s+minutes?\b", "", msg_text)
                msg_text = re.sub(r"(?i)\bin\s+\d+\s+hours?\b", "", msg_text)
                msg_text = re.sub(r"(?i)\btomorrow\s+at\s+\d+(?::\d+)?\s*(?:am|pm)?\b", "", msg_text)
                msg_text = re.sub(r"(?i)\bat\s+\d+(?::\d+)?\s*(?:am|pm)?\b", "", msg_text)
                msg_text = re.sub(r"(?i)\bon\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s+at\s+\d+(?::\d+)?\s*(?:am|pm)?\b", "", msg_text)
                msg_text = re.sub(r"(?i)\b(?:every\s+day|daily|every\s+week|weekly)\b", "", msg_text)
                msg_text = re.sub(r"\s+", " ", msg_text).strip()
                if not msg_text:
                    msg_text = "Reminder"

                # Detect recurrence
                text_lower = text.lower()
                recurrence = None
                if "every day" in text_lower or "daily" in text_lower:
                    recurrence = "daily"
                elif "every week" in text_lower or "weekly" in text_lower:
                    recurrence = "weekly"

                created_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                trigger_time_str = trigger_time.strftime("%Y-%m-%dT%H:%M:%SZ")

                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "INSERT INTO reminders (user_id, chat_id, message, trigger_time_utc, created_at, fired, recurrence) VALUES (?, ?, ?, ?, ?, 0, ?)",
                        (str(user_id), str(chat_id), msg_text, trigger_time_str, created_at, recurrence)
                    )
                    conn.commit()
                    reminder_id = cursor.lastrowid
                finally:
                    conn.close()

                await self.send_response(message, {
                    "status": "set",
                    "reminder_id": reminder_id,
                    "trigger_time": trigger_time_str,
                    "message": msg_text,
                    "recurrence": recurrence,
                })

            elif action == "list":
                conn = sqlite3.connect(self.db_path)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "SELECT id, message, trigger_time_utc, recurrence FROM reminders WHERE user_id = ? AND fired = 0",
                        (str(user_id),)
                    )
                    rows = cursor.fetchall()
                finally:
                    conn.close()

                reminders_list = [dict(r) for r in rows]
                await self.send_response(message, {
                    "status": "success",
                    "reminders": reminders_list,
                })

            elif action == "delete":
                reminder_id = payload.get("reminder_id")
                if not reminder_id:
                    await self.send_response(message, {"status": "error", "error": "Missing reminder_id."})
                    return

                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "DELETE FROM reminders WHERE id = ? AND user_id = ?",
                        (int(reminder_id), str(user_id))
                    )
                    conn.commit()
                    changes = cursor.rowcount
                finally:
                    conn.close()

                if changes == 0:
                    await self.send_response(message, {"status": "error", "error": "Reminder not found or unauthorized."})
                else:
                    await self.send_response(message, {
                        "status": "success",
                        "message": "Reminder deleted successfully."
                    })

            elif action == "snooze":
                reminder_id = payload.get("reminder_id")
                minutes = payload.get("minutes", 5)
                if not reminder_id:
                    await self.send_response(message, {"status": "error", "error": "Missing reminder_id."})
                    return

                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                try:
                    cursor.execute("SELECT trigger_time_utc FROM reminders WHERE id = ? AND user_id = ?", (int(reminder_id), str(user_id)))
                    row = cursor.fetchone()
                    if row:
                        current_trigger = datetime.datetime.strptime(row[0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
                        new_trigger = current_trigger + datetime.timedelta(minutes=int(minutes))
                        new_trigger_str = new_trigger.strftime("%Y-%m-%dT%H:%M:%SZ")
                        cursor.execute(
                            "UPDATE reminders SET trigger_time_utc = ?, fired = 0 WHERE id = ?",
                            (new_trigger_str, int(reminder_id))
                        )
                        conn.commit()
                        await self.send_response(message, {
                            "status": "success",
                            "message": f"Reminder snoozed by {minutes} minutes."
                        })
                    else:
                        await self.send_response(message, {"status": "error", "error": "Reminder not found."})
                finally:
                    conn.close()

            elif action == "create":
                # Medication reminder creation (type="medication")
                reminder_type = payload.get("type", "")
                if reminder_type != "medication":
                    await self.send_response(message, {"status": "error", "error": f"Unsupported create type: {reminder_type}"})
                    return

                drug_name = payload.get("drug_name", "")
                dosage = payload.get("dosage", "")
                schedule_text = payload.get("schedule_text", "")
                trigger_at = payload.get("trigger_at", [])

                if not drug_name or not trigger_at:
                    await self.send_response(message, {"status": "error", "error": "Missing drug_name or trigger_at for medication reminder."})
                    return

                msg_text = f"💊 Time to take your medication: {drug_name} {dosage}. Dosage: 1 tablet. Schedule: {schedule_text}"
                created_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                inserted_ids = []

                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                try:
                    for trigger_ts in trigger_at:
                        # Accept ISO string or epoch float
                        if isinstance(trigger_ts, (int, float)):
                            trigger_dt = datetime.datetime.fromtimestamp(trigger_ts, tz=datetime.timezone.utc)
                            trigger_str = trigger_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                        else:
                            trigger_str = str(trigger_ts)
                        cursor.execute(
                            "INSERT INTO reminders (user_id, chat_id, message, trigger_time_utc, created_at, fired, recurrence) VALUES (?, ?, ?, ?, ?, 0, ?)",
                            (str(user_id), str(chat_id), msg_text, trigger_str, created_at, None)
                        )
                        inserted_ids.append(cursor.lastrowid)
                    conn.commit()
                finally:
                    conn.close()

                await self.send_response(message, {
                    "status": "created",
                    "medication": drug_name,
                    "reminders_created": len(inserted_ids),
                    "reminder_ids": inserted_ids,
                })

            else:
                await self.send_response(message, {"status": "error", "error": f"Unknown action: {action}"})

        except Exception as e:
            timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            append_wiki_entry(
                agent_id=self.agent_id,
                entry={
                    "correlation_id": message.get("correlation_id") if isinstance(message, dict) else getattr(message, "correlation_id", "unknown"),
                    "error_type": "ReminderAgentProcessError",
                    "context": f"Failed in process action {action}: {e}",
                    "resolution": "Check database connection or input format",
                    "timestamp": timestamp,
                    "validation": "Failed",
                    "related_agents": [self.agent_id]
                }
            )
            await self.send_response(message, {"status": "error", "error": str(e)})
