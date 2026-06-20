import os
import sys
import shutil
import tempfile
import time
import asyncio
import unittest
import sqlite3
import re
from unittest.mock import MagicMock, AsyncMock, patch

from aerovyu.agents.data_management.database_agent import DatabaseAgent
from aerovyu.core.schema import Message

class MockBus:
    def __init__(self):
        self.sent = []

    async def send_message(self, target, message):
        self.sent.append((target, message))

    async def register(self, agent_id, capabilities):
        pass

    async def discover(self, capability):
        return []

class MockTokenAuthority:
    def create_token(self, session_id, capabilities, lifespan=3600):
        return "mock-jwt"

    def verify_token(self, token, required_capability):
        return {"sub": "test", "capabilities": [required_capability]}

class TestDatabaseAgent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.orig_dir = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        
        # Ensure sys.path includes the original directory so imports work
        if self.orig_dir not in sys.path:
            sys.path.insert(0, self.orig_dir)

        self.bus = MockBus()
        self.token_authority = MockTokenAuthority()
        self.data_vault = MagicMock()
        
        # We can now instantiate the DatabaseAgent
        self.agent = DatabaseAgent("agent-database", self.bus, self.token_authority, self.data_vault)
        # Mock send_response for simple processed checks
        self.agent.send_response = AsyncMock()

    async def asyncTearDown(self):
        if self.agent and self.agent._connection:
            try:
                self.agent._connection.close()
            except Exception:
                pass
        os.chdir(self.orig_dir)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    async def test_store_and_query(self):
        # Ensure test directory for data_lake exists
        os.makedirs("data_lake", exist_ok=True)
        test_file = os.path.join("data_lake", "file.enc")
        with open(test_file, "w") as f:
            f.write("test")

        # 1. Test Store Action
        msg = {
            "sender": "test",
            "receiver": "agent-database",
            "correlation_id": "c-1",
            "token": "t",
            "type": "storage.database",
            "payload": {
                "action": "store",
                "correlation_id": "c-1",
                "url": "http://example.com/1",
                "vault_path": test_file,
                "plaintext_sha256": "plain123",
                "ciphertext_sha256": "cipher123",
                "source": "scraper"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        store_res = self.agent.send_response.call_args[0][1]
        self.assertEqual(store_res["status"], "success")
        self.assertEqual(store_res["correlation_id"], "c-1")

        # 2. Test Query Action
        self.agent.send_response.reset_mock()
        query_msg = {
            "sender": "test",
            "receiver": "agent-database",
            "correlation_id": "c-2",
            "token": "t",
            "type": "storage.database",
            "claims": {"capabilities": ["storage.database"]},
            "payload": {
                "action": "query",
                "field": "correlation_id",
                "value": "c-1"
            }
        }
        await asyncio.wait_for(self.agent.process(query_msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        query_res = self.agent.send_response.call_args[0][1]
        self.assertEqual(query_res["status"], "success")
        records = query_res["records"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["url"], "http://example.com/1")

    async def test_path_traversal_rejected(self):
        # 1. Standard path traversal rejection
        msg = {
            "sender": "test",
            "receiver": "agent-database",
            "correlation_id": "c-trav",
            "token": "t",
            "type": "storage.database",
            "payload": {
                "action": "store",
                "correlation_id": "c-trav",
                "url": "http://example.com/trav",
                "vault_path": "data/index.db",  # outside data_lake
                "plaintext_sha256": "p",
                "ciphertext_sha256": "c",
                "source": "scraper"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        self.agent.send_response.assert_called_once()
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "error")
        self.assertIn("Path traversal detected", res["error"])

        # 2. Symlink path traversal case
        self.agent.send_response.reset_mock()
        os.makedirs("data_lake", exist_ok=True)
        # Create a symlink in data_lake pointing outside
        outside_file = os.path.abspath("data/index.db")
        symlink_path = os.path.join("data_lake", "symlink_exploit")
        try:
            os.symlink(outside_file, symlink_path)
            symlink_supported = True
        except (OSError, NotImplementedError):
            symlink_supported = False

        if symlink_supported:
            msg_sym = {
                "sender": "test",
                "receiver": "agent-database",
                "correlation_id": "c-sym",
                "token": "t",
                "type": "storage.database",
                "payload": {
                    "action": "store",
                    "correlation_id": "c-sym",
                    "url": "http://example.com/sym",
                    "vault_path": symlink_path,
                    "plaintext_sha256": "p",
                    "ciphertext_sha256": "c",
                    "source": "scraper"
                }
            }
            await asyncio.wait_for(self.agent.process(msg_sym), timeout=5.0)
            res_sym = self.agent.send_response.call_args[0][1]
            self.assertEqual(res_sym["status"], "error")
            self.assertIn("Path traversal detected", res_sym["error"])

    async def test_duplicate_correlation_id_rejected(self):
        os.makedirs("data_lake", exist_ok=True)
        test_file = os.path.join("data_lake", "file.enc")
        with open(test_file, "w") as f:
            f.write("test")

        msg = {
            "sender": "test",
            "receiver": "agent-database",
            "correlation_id": "dup-1",
            "token": "t",
            "type": "storage.database",
            "payload": {
                "action": "store",
                "correlation_id": "dup-1",
                "url": "http://example.com/1",
                "vault_path": test_file,
                "plaintext_sha256": "p",
                "ciphertext_sha256": "c",
                "source": "scraper"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        
        self.agent.send_response.reset_mock()
        # Duplicate correlation id with scraper source (rejected)
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "error")
        self.assertIn("Correlation ID already exists", res["error"])

    async def test_query_timeout(self):
        # Mock database query to throw an interrupted exception (like SQLite set_progress_handler)
        with patch.object(self.agent, "_db_query", side_effect=sqlite3.OperationalError("interrupted")):
            msg = {
                "sender": "test",
                "receiver": "agent-database",
                "correlation_id": "c-timeout",
                "token": "t",
                "type": "storage.database",
                "payload": {
                    "action": "query",
                    "field": "correlation_id",
                    "value": "x"
                }
            }
            await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
            res = self.agent.send_response.call_args[0][1]
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["error"], "Query timed out.")

    async def test_schema_version_check(self):
        # 1. Test fresh DB instantiation (handled in asyncSetUp already, but let's test manually)
        db_path = "data/schema_test.db"
        if os.path.exists(db_path):
            os.unlink(db_path)
            
        agent_fresh = DatabaseAgent("db-fresh", self.bus, self.token_authority, self.data_vault)
        agent_fresh.db_path = db_path
        agent_fresh._init_database()
        
        # Verify schema version table is created with version 1
        cursor = agent_fresh._connection.execute("SELECT version FROM schema_version;")
        row = cursor.fetchone()
        self.assertEqual(row["version"], 1)
        agent_fresh._connection.close()

        # 2. Test mismatch (version > 1 raises exception)
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE schema_version SET version = 2;")
        conn.commit()
        conn.close()

        agent_mismatch = DatabaseAgent("db-mismatch", self.bus, self.token_authority, self.data_vault)
        agent_mismatch.db_path = db_path
        with self.assertRaises(Exception) as context:
            agent_mismatch._init_database()
        self.assertIn("Database schema is newer than this agent supports", str(context.exception))
        agent_mismatch._connection.close()

    async def test_health_check(self):
        # Test healthy check response
        msg = {
            "sender": "test",
            "receiver": "agent-database",
            "correlation_id": "c-health",
            "token": "t",
            "type": "storage.database",
            "payload": {
                "action": "health"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["integrity"], "ok")

    async def test_vacuum_creates_backup(self):
        # 1. Test vacuum backup creation
        msg = {
            "sender": "test",
            "receiver": "agent-database",
            "correlation_id": "c-vac",
            "token": "t",
            "type": "storage.database",
            "payload": {
                "action": "vacuum"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        self.assertTrue(os.path.exists(res["backup_path"]))

    async def test_vacuum_backup_rotation(self):
        os.makedirs("data", exist_ok=True)
        # Create some old backup files
        open("data/index_backup.db", "w").close()
        open("data/index_backup_100.db", "w").close()
        open("data/index_backup_200.db", "w").close()
        open("data/index_backup_300.db", "w").close()

        # Run rotation
        self.agent._rotate_backups()

        # Check files in data directory starting with index_backup
        backup_files = [f for f in os.listdir("data") if f.startswith("index_backup")]
        # We renamed index_backup.db to index_backup_{current_timestamp}.db
        # So we should have the newly renamed timestamped one, plus the next most recent one (300).
        # Total rotated backups kept: 2.
        self.assertEqual(len(backup_files), 2)
        self.assertIn("index_backup_300.db", backup_files)
        self.assertNotIn("index_backup_100.db", backup_files)
        self.assertNotIn("index_backup_200.db", backup_files)

    async def test_source_tag_preserved(self):
        os.makedirs("data_lake", exist_ok=True)
        test_file = os.path.join("data_lake", "file.enc")
        with open(test_file, "w") as f:
            f.write("test")

        # 1. Store with source "web_scraper"
        msg1 = {
            "sender": "test", "receiver": "agent-database", "correlation_id": "c-tag", "token": "t",
            "type": "storage.database",
            "payload": {
                "action": "store", "correlation_id": "c-tag", "url": "http://example.com",
                "vault_path": test_file, "plaintext_sha256": "p", "ciphertext_sha256": "c",
                "source": "web_scraper"
            }
        }
        await asyncio.wait_for(self.agent.process(msg1), timeout=5.0)

        # 2. Update with source "internal"
        self.agent.send_response.reset_mock()
        msg2 = {
            "sender": "test", "receiver": "agent-database", "correlation_id": "c-tag", "token": "t",
            "type": "storage.database",
            "payload": {
                "action": "store", "correlation_id": "c-tag", "url": "http://example.com/updated",
                "vault_path": test_file, "plaintext_sha256": "p2", "ciphertext_sha256": "c2",
                "source": "internal"
            }
        }
        await asyncio.wait_for(self.agent.process(msg2), timeout=5.0)
        res_store = self.agent.send_response.call_args[0][1]
        self.assertEqual(res_store["status"], "success")

        # 3. Query and verify it was updated to "internal"
        self.agent.send_response.reset_mock()
        query_msg = {
            "sender": "test", "receiver": "agent-database", "correlation_id": "c-tag-q", "token": "t",
            "type": "storage.database",
            "claims": {"capabilities": ["storage.database"]},
            "payload": {
                "action": "query", "field": "correlation_id", "value": "c-tag"
            }
        }
        await asyncio.wait_for(self.agent.process(query_msg), timeout=5.0)
        res_query = self.agent.send_response.call_args[0][1]
        record = res_query["records"][0]
        self.assertEqual(record["source"], "internal")
        self.assertEqual(record["url"], "http://example.com/updated")

    async def test_internal_fields_stripped_for_non_admin(self):
        os.makedirs("data_lake", exist_ok=True)
        test_file = os.path.join("data_lake", "file.enc")
        with open(test_file, "w") as f:
            f.write("test")

        msg = {
            "sender": "test", "receiver": "agent-database", "correlation_id": "c-strip", "token": "t",
            "type": "storage.database",
            "payload": {
                "action": "store", "correlation_id": "c-strip", "url": "http://example.com",
                "vault_path": test_file, "plaintext_sha256": "p_secret", "ciphertext_sha256": "c_secret",
                "source": "scraper"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)

        # 1. Non-admin query (plaintext_sha256 and ciphertext_sha256 stripped)
        self.agent.send_response.reset_mock()
        query_non_admin = {
            "sender": "test", "receiver": "agent-database", "correlation_id": "c-q-1", "token": "t",
            "type": "storage.database",
            "claims": {"capabilities": ["storage.database"]},  # missing storage.database.admin
            "payload": {
                "action": "query", "field": "correlation_id", "value": "c-strip"
            }
        }
        await asyncio.wait_for(self.agent.process(query_non_admin), timeout=5.0)
        res1 = self.agent.send_response.call_args[0][1]
        rec1 = res1["records"][0]
        self.assertNotIn("plaintext_sha256", rec1)
        self.assertNotIn("ciphertext_sha256", rec1)

        # 2. Admin query (checksums preserved)
        self.agent.send_response.reset_mock()
        query_admin = {
            "sender": "test", "receiver": "agent-database", "correlation_id": "c-q-2", "token": "t",
            "type": "storage.database",
            "claims": {"capabilities": ["storage.database", "storage.database.admin"]},
            "payload": {
                "action": "query", "field": "correlation_id", "value": "c-strip"
            }
        }
        await asyncio.wait_for(self.agent.process(query_admin), timeout=5.0)
        res2 = self.agent.send_response.call_args[0][1]
        rec2 = res2["records"][0]
        self.assertEqual(rec2["plaintext_sha256"], "p_secret")
        self.assertEqual(rec2["ciphertext_sha256"], "c_secret")

    async def test_startup_integrity_fallback(self):
        # 1. Create a corrupted main db file and a healthy backup db
        db_path = "data/corrupt_test.db"
        backup_path = "data/index_backup.db"
        os.makedirs("data", exist_ok=True)
        
        # Write random junk to corrupt_test.db to fail SQLite opening/integrity check
        with open(db_path, "wb") as f:
            f.write(b"this is completely corrupted junk not sqlite format")

        # Create a valid sqlite db for backup
        if os.path.exists(backup_path):
            try:
                os.unlink(backup_path)
            except Exception:
                pass
        conn = sqlite3.connect(backup_path)
        conn.execute("CREATE TABLE schema_version (version INTEGER);")
        conn.execute("INSERT INTO schema_version (version) VALUES (1);")
        conn.execute("""
            CREATE TABLE scrape_index (
                correlation_id TEXT PRIMARY KEY,
                url TEXT,
                timestamp TEXT,
                vault_path TEXT,
                plaintext_sha256 TEXT,
                ciphertext_sha256 TEXT,
                source TEXT,
                upload_session_id TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            );
        """)
        conn.commit()
        conn.close()

        # Instantiate agent pointing to the corrupt db path
        agent = DatabaseAgent("db-corrupt", self.bus, self.token_authority, self.data_vault)
        agent.db_path = db_path
        
        # It should catch the failure, see the backup, and restore it!
        agent._init_database()
        
        # Verify connection is valid and we can query schema_version
        cursor = agent._connection.execute("SELECT version FROM schema_version;")
        row = cursor.fetchone()
        self.assertEqual(row["version"], 1)
        agent._connection.close()

    async def test_background_vacuum_scheduled(self):
        # Verify self._vacuum_task is created and is an asyncio.Task when agent runs
        run_task = asyncio.create_task(self.agent.run())
        await asyncio.sleep(0.01)
        try:
            self.assertIsNotNone(self.agent._vacuum_task)
            self.assertIsInstance(self.agent._vacuum_task, asyncio.Task)
        finally:
            run_task.cancel()
            try:
                await run_task
            except asyncio.CancelledError:
                pass

    async def test_vacuum_unsupported_version(self):
        # Mock sqlite_version_info < (3, 27, 0)
        with patch("sqlite3.sqlite_version_info", (3, 25, 0)):
            agent_old = DatabaseAgent("db-old", self.bus, self.token_authority, self.data_vault)
            self.assertFalse(agent_old._vacuum_supported)

            msg = {
                "sender": "test",
                "receiver": "agent-database",
                "correlation_id": "c-vac-fail",
                "token": "t",
                "type": "storage.database",
                "payload": {
                    "action": "vacuum"
                }
            }
            agent_old.send_response = AsyncMock()
            await asyncio.wait_for(agent_old.process(msg), timeout=5.0)
            res = agent_old.send_response.call_args[0][1]
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["error"], "VACUUM INTO not supported on this SQLite version.")
            agent_old._connection.close()

    async def test_query_large_dataset_succeeds(self):
        # Insert 500 rows into scrape_index
        os.makedirs("data_lake", exist_ok=True)
        test_file = os.path.join("data_lake", "large_file.enc")
        with open(test_file, "w") as f:
            f.write("large dataset test")

        for i in range(500):
            self.agent._connection.execute(
                "INSERT INTO scrape_index (correlation_id, url, timestamp, vault_path, plaintext_sha256, ciphertext_sha256, source) VALUES (?, ?, ?, ?, ?, ?, ?);",
                (f"corr-{i}", f"http://example.com/{i}", "2026-05-25T12:00:00Z", test_file, f"plain-{i}", f"cipher-{i}", "scraper")
            )
        self.agent._connection.commit()

        msg = {
            "sender": "test",
            "receiver": "agent-database",
            "correlation_id": "c-large-query",
            "token": "t",
            "type": "storage.database",
            "claims": {"capabilities": ["storage.database"]},
            "payload": {
                "action": "query",
                "field": "source",
                "value": "scraper"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "success")
        records = res["records"]
        self.assertEqual(len(records), 500)

    async def test_force_downgrade_recreates_db(self):
        db_path = "data/schema_test_downgrade.db"
        if os.path.exists(db_path):
            os.unlink(db_path)
            
        agent_fresh = DatabaseAgent("db-fresh", self.bus, self.token_authority, self.data_vault)
        agent_fresh.db_path = db_path
        agent_fresh._init_database()
        
        # Manually update schema version to 2 (simulating a future schema)
        agent_fresh._connection.execute("UPDATE schema_version SET version = 2;")
        agent_fresh._connection.commit()
        agent_fresh._connection.close()

        # Try to initialize again with AEROVYU_DB_FORCE_DOWNGRADE=1
        with patch.dict(os.environ, {"AEROVYU_DB_FORCE_DOWNGRADE": "1"}):
            agent_downgrade = DatabaseAgent("db-downgrade", self.bus, self.token_authority, self.data_vault)
            agent_downgrade.db_path = db_path
            agent_downgrade._init_database()
            
            # Should recreate db and set schema version back to 1
            cursor = agent_downgrade._connection.execute("SELECT version FROM schema_version;")
            row = cursor.fetchone()
            self.assertEqual(row["version"], 1)
            agent_downgrade._connection.close()

    async def test_path_traversal_non_existent(self):
        # Path does not exist. It should use directory portion, which points to parent and get rejected.
        msg = {
            "sender": "test",
            "receiver": "agent-database",
            "correlation_id": "c-trav-nonexist",
            "token": "t",
            "type": "storage.database",
            "payload": {
                "action": "store",
                "correlation_id": "c-trav-nonexist",
                "url": "http://example.com/trav",
                "vault_path": "data_lake/../../outside.enc",  # non-existent but traversal path
                "plaintext_sha256": "p",
                "ciphertext_sha256": "c",
                "source": "scraper"
            }
        }
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = self.agent.send_response.call_args[0][1]
        self.assertEqual(res["status"], "error")
        self.assertIn("Path traversal detected", res["error"])

    async def test_integrity_error_regex_matching(self):
        os.makedirs("data_lake", exist_ok=True)
        test_file = os.path.join("data_lake", "file.enc")
        with open(test_file, "w") as f:
            f.write("test")

        # Let's mock _db_store to raise a custom IntegrityError
        # e.g. "UNIQUE constraint failed: scrape_index.correlation_id"
        err = sqlite3.IntegrityError("UNIQUE constraint failed: scrape_index.correlation_id")
        setattr(err, "sqlite_errorcode", 2067)
        setattr(err, "sqlite_errorname", "SQLITE_CONSTRAINT_UNIQUE")
        
        with patch.object(self.agent, "_connection") as mock_conn:
            # We want connection.execute to raise the mock error
            mock_conn.execute.side_effect = err
            
            msg = {
                "sender": "test",
                "receiver": "agent-database",
                "correlation_id": "c-regex-fail",
                "token": "t",
                "type": "storage.database",
                "payload": {
                    "action": "store",
                    "correlation_id": "c-regex-fail",
                    "url": "http://example.com",
                    "vault_path": test_file,
                    "plaintext_sha256": "p",
                    "ciphertext_sha256": "c",
                    "source": "scraper"
                }
            }
            await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
            res = self.agent.send_response.call_args[0][1]
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["error"], "Correlation ID already exists.")
